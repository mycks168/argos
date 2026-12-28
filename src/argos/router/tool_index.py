"""発話に近いツールを、ベクトル検索で数個に絞る。

ツールが増えても、振り分けの LLM に見せるツールの数を一定に保つために使う。
索引作りは文の数だけ時間がかかるので別スレッドで行い、発話のときは、できている索引で探すだけにする。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from argos.router.embedding_client import EmbeddingClient, EmbeddingError, Vectors
from argos.router.tool_spec import ToolSpec
from argos.router.vector_cache import VectorCache

log = logging.getLogger(__name__)

# 1回の問い合わせでベクトルにする文の数。まとめすぎると、索引作りの間に届いた発話の検索が待たされる。
EMBED_BATCH_SIZE = 8

# ツール名 → 検索の手がかりにする文
ToolTexts = dict[str, tuple[str, ...]]


def _tool_texts(tools: Mapping[str, ToolSpec]) -> ToolTexts:
    """ツールごとに、検索の手がかりにする文を集める。

    説明と発話の例のほか、取り出した選択肢も1つずつ文にする。スロット名のように、定義のどこにも書かれない言葉で
    話しかけられても、候補に残すため。
    """
    return {
        name: (
            spec.description,
            *spec.examples,
            *(f"{spec.description}：{choice}" for param in spec.params if param.choices_from for choice in param.choices),
        )
        for name, spec in tools.items()
    }


@dataclass(frozen=True)
class _Snapshot:
    """できあがった索引。names と vectors の行は同じ順に並ぶ。"""

    source: ToolTexts
    names: tuple[str, ...]
    vectors: Vectors


class ToolIndex:
    """ツールの説明と例文の索引を持ち、発話に近いツールの名前を返す。"""

    def __init__(self, client: EmbeddingClient, cache: VectorCache, limit: int) -> None:
        """ベクトルを作る役・保存先・候補の数を受け取る。"""
        self._client = client
        self._cache = cache
        self._limit = limit
        self._snapshot: _Snapshot | None = None
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def search(self, text: str, tools: Mapping[str, ToolSpec], timeout_seconds: float) -> list[str]:
        """発話に近い順に、いま使えるツールの名前を返す。探せなければ EmbeddingError を送出する。

        定義が変わっていたら裏で作り直しを始め、終わるまでは前の索引で探す。
        """
        snapshot = self._snapshot
        if snapshot is None or snapshot.source != _tool_texts(tools):
            self.refresh(tools)
        if snapshot is None:
            raise EmbeddingError("index_not_ready")
        try:
            query = self._client.embed([text], timeout_seconds)[0]
        except EmbeddingError:
            # モデルがメモリから降りていると、読み込みに数秒かかる。次の発話に間に合うよう、裏で読み込ませる。
            self.refresh(tools)
            raise
        if query.shape[0] != snapshot.vectors.shape[1]:
            raise EmbeddingError("embed_error", "発話と索引のベクトルの長さが違います")
        return self._nearest(snapshot, query, tools)

    def _nearest(self, snapshot: _Snapshot, query: Vectors, tools: Mapping[str, ToolSpec]) -> list[str]:
        """近い文から順にツール名を拾う。同じツールは1回だけ数え、消えたツールは飛ばす。"""
        found: list[str] = []
        for row in np.argsort(-(snapshot.vectors @ query)):
            name = snapshot.names[int(row)]
            if name in tools and name not in found:
                found.append(name)
            if len(found) == self._limit:
                break
        return found

    def refresh(self, tools: Mapping[str, ToolSpec]) -> None:
        """索引作りを裏で始める。すでに作っている途中なら何もしない。"""
        source = _tool_texts(tools)
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._rebuild, args=(source,), name="router-index", daemon=True)
            self._worker.start()

    def wait(self, timeout_seconds: float) -> bool:
        """作っている途中の索引を待つ。時間内に終われば True。"""
        worker = self._worker
        if worker is not None:
            worker.join(timeout_seconds)
        return worker is None or not worker.is_alive()

    def _rebuild(self, source: ToolTexts) -> None:
        """足りない文だけベクトルにして、索引を差し替える。失敗したら前の索引を残す。"""
        started = time.monotonic()
        texts = list(dict.fromkeys(text for tool_texts in source.values() for text in tool_texts))
        if not texts:
            return
        saved = self._cache.load()
        missing = [text for text in texts if text not in saved]
        try:
            # 足りない文がなくても1文だけ問い合わせ、最初の発話の前にモデルを読み込ませておく。
            self._client.embed(texts[:1])
            for start in range(0, len(missing), EMBED_BATCH_SIZE):
                batch = missing[start : start + EMBED_BATCH_SIZE]
                saved.update(zip(batch, self._client.embed(batch), strict=True))
            rows = [(name, saved[text]) for name, tool_texts in source.items() for text in tool_texts]
            vectors = np.stack([vector for _, vector in rows])
        except (EmbeddingError, ValueError) as exc:
            log.warning("ツールの索引を作れませんでした。前の索引があれば使い続けます: %s", exc)
            return
        current = {text: saved[text] for text in texts}
        if missing:
            self._cache.save(current)
        self._snapshot = _Snapshot(source, tuple(name for name, _ in rows), vectors)
        log.info("ツールの索引を作りました: ツール%d個 文%d件（新しく作った文%d件、%.1f秒）",
                 len(source), len(texts), len(missing), time.monotonic() - started)
