"""ツールの候補をベクトル検索で絞る部品（ベクトル化・保存・索引）のテスト。"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pytest
import requests

from argos.config.ollama_endpoint import OllamaEndpoint
from argos.router.embedding_client import EmbeddingClient, EmbeddingError
from argos.router.tool_index import EMBED_BATCH_SIZE, ToolIndex
from argos.router.tool_spec import ToolSpec
from argos.router.vector_cache import VectorCache

WAIT_SECONDS = 5
# 文に含まれる語で向きが決まる、偽物の埋め込み
AXES = ("地図", "天気", "タイマー")


class FakeResponse:
    """requests.Response の偽物。"""

    def __init__(self, data, status=200):
        """返す JSON と状態コードを保持する。"""
        self._data = data
        self._status = status

    def raise_for_status(self):
        """失敗の状態コードなら例外にする。"""
        if self._status >= 400:
            raise requests.HTTPError(str(self._status))

    def json(self):
        """JSON を返す。"""
        return self._data


class FakeEmbedServer:
    """/api/embed の偽物。語の有無をベクトルにして返す。"""

    def __init__(self):
        """送られた文と、次に起こす例外と、応答を止めておく門を用意する。"""
        self.inputs = []
        self.timeouts = []
        self.error = None
        self.width = len(AXES) + 1
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, url, *, json, timeout):
        """文ごとのベクトルを返す。"""
        assert self.gate.wait(WAIT_SECONDS)
        assert url == "http://ollama-host:11434/api/embed"
        self.inputs.append(json["input"])
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        rows = [[3.0 if axis in text else 0.0 for axis in AXES] + [0.1] for text in json["input"]]
        return FakeResponse({"embeddings": [row[-self.width :] for row in rows]})


def _client(post, model="embeddinggemma"):
    """偽物の ollama につないだクライアントを作る。"""
    return EmbeddingClient(OllamaEndpoint("http://ollama-host:11434/", model, timeout_seconds=30), post=post)


def _spec(name, description, *examples):
    """検索の対象にするツールを作る。"""
    return ToolSpec(name=name, description=description, command=("x",), reply="x", source=Path("x"), examples=examples)


def _tools(*specs):
    """名前で引ける形にする。"""
    return {spec.name: spec for spec in specs}


TOOLS = _tools(_spec("map_zoom", "地図を拡大する", "地図を大きくして"), _spec("weather", "天気を答える"), _spec("timer", "タイマーを始める"))


def _index(tmp_path, server, limit=2):
    """偽物の ollama を使う索引を作る。"""
    return ToolIndex(_client(server), VectorCache(tmp_path / "cache/vectors.npz", "embeddinggemma"), limit)


def _ready_index(tmp_path, server, tools=TOOLS, limit=2):
    """できあがった索引を作る。"""
    index = _index(tmp_path, server, limit)
    index.refresh(tools)
    assert index.wait(WAIT_SECONDS)
    return index


def test_embed_normalizes_and_uses_given_timeout():
    """長さを1にそろえ、待ち時間を省くと接続先の設定を使う。"""
    server = FakeEmbedServer()
    client = _client(server)
    vectors = client.embed(["地図", "天気"], 0.5)
    client.embed(["地図"])
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)
    assert server.timeouts == [0.5, 30]


@pytest.mark.parametrize(
    ("post", "reason"),
    [
        (lambda *_a, **_k: (_ for _ in ()).throw(requests.Timeout()), "embed_timeout"),
        (lambda *_a, **_k: (_ for _ in ()).throw(requests.ConnectionError()), "embed_error"),
        (lambda *_a, **_k: FakeResponse({}, status=404), "embed_error"),
        (lambda *_a, **_k: FakeResponse([]), "embed_error"),
        (lambda *_a, **_k: FakeResponse({"embeddings": [["x"]]}), "embed_error"),
        (lambda *_a, **_k: FakeResponse({"embeddings": [[1.0], [2.0]]}), "embed_error"),
        (lambda *_a, **_k: FakeResponse({"embeddings": [[0.0, 0.0]]}), "embed_error"),
    ],
)
def test_embed_failures_have_reason(post, reason):
    """通信の失敗と、数や値のおかしい応答は、理由の符号付きの例外にする。"""
    with pytest.raises(EmbeddingError) as caught:
        _client(post).embed(["文"])
    assert caught.value.reason == reason


def test_search_returns_nearest_tools_up_to_limit(tmp_path):
    """近い順に、同じツールを重ねずに、決めた数まで返す。"""
    index = _ready_index(tmp_path, FakeEmbedServer())
    names = index.search("天気どう？", TOOLS, 0.5)
    assert names[0] == "weather" and len(names) == 2
    assert index.search("地図", TOOLS, 0.5)[0] == "map_zoom"
    assert len(_ready_index(tmp_path, FakeEmbedServer(), limit=9).search("地図", TOOLS, 0.5)) == 3


def test_search_before_index_is_ready_starts_building(tmp_path):
    """索引がまだなければすぐに諦め、裏で作り始める。"""
    index = _index(tmp_path, FakeEmbedServer())
    with pytest.raises(EmbeddingError) as caught:
        index.search("地図", TOOLS, 0.5)
    assert caught.value.reason == "index_not_ready"
    assert index.wait(WAIT_SECONDS)
    assert index.search("地図", TOOLS, 0.5)[0] == "map_zoom"


def test_changed_tools_are_rebuilt_in_background(tmp_path):
    """定義が変わったら、増えた文だけを裏でベクトルにする。消えたツールは作り直しを待たずに外す。"""
    server = FakeEmbedServer()
    index = _ready_index(tmp_path, server)
    changed = _tools(TOOLS["map_zoom"], TOOLS["timer"], _spec("forecast", "天気の予報を出す"))
    server.inputs.clear()

    assert "weather" not in index.search("天気", changed, 0.5)
    assert index.wait(WAIT_SECONDS)
    assert index.search("天気", changed, 0.5)[0] == "forecast"
    assert ["天気の予報を出す"] in server.inputs


def test_refresh_runs_one_worker_at_a_time(tmp_path):
    """作っている途中で頼まれても、二重には作らない。"""
    server = FakeEmbedServer()
    index = _index(tmp_path, server)
    assert index.wait(0)  # 何も作っていなければ待たない
    server.gate.clear()
    index.refresh(TOOLS)
    index.refresh(TOOLS)
    assert not index.wait(0.01)
    server.gate.set()
    assert index.wait(WAIT_SECONDS)
    assert len(server.inputs) == 2  # モデルの読み込みを兼ねた1文と、4文をまとめた1回


def test_saved_vectors_are_reused_after_restart(tmp_path):
    """再起動しても、保存済みの文は作り直さない。モデルを読み込ませる1文だけ問い合わせる。"""
    _ready_index(tmp_path, FakeEmbedServer())
    server = FakeEmbedServer()
    index = _ready_index(tmp_path, server)
    assert server.inputs == [["地図を拡大する"]]
    assert index.search("天気", TOOLS, 0.5)[0] == "weather"


def test_many_texts_are_sent_in_batches(tmp_path):
    """文が多いときは分けて送り、途中に届いた発話の検索を待たせすぎない。"""
    server = FakeEmbedServer()
    _ready_index(tmp_path, server, _tools(*(_spec(f"tool_{number}", f"地図{number}") for number in range(EMBED_BATCH_SIZE + 1))))
    assert [len(batch) for batch in server.inputs] == [1, EMBED_BATCH_SIZE, 1]


def test_failed_rebuild_keeps_previous_index(tmp_path, caplog):
    """作り直しに失敗しても、前の索引で探し続ける。"""
    server = FakeEmbedServer()
    index = _ready_index(tmp_path, server)
    server.error = requests.ConnectionError()
    index.refresh({**TOOLS, **_tools(_spec("extra", "新しい"))})
    assert index.wait(WAIT_SECONDS)
    server.error = None
    assert index.search("地図", TOOLS, 0.5)[0] == "map_zoom"
    assert "索引を作れませんでした" in caplog.text


def test_failed_query_warms_up_model(tmp_path):
    """発話のベクトル化に失敗したら、次に間に合うよう、裏でモデルを読み込ませる。"""
    server = FakeEmbedServer()
    index = _ready_index(tmp_path, server)
    server.error = requests.Timeout()
    server.inputs.clear()
    with pytest.raises(EmbeddingError) as caught:
        index.search("地図", TOOLS, 0.5)
    assert caught.value.reason == "embed_timeout"
    assert index.wait(WAIT_SECONDS)
    assert server.inputs == [["地図"], ["地図を拡大する"]]


def test_query_with_different_width_is_rejected(tmp_path):
    """同じ名前のモデルが入れ替わって長さが変わったら、比べずに諦める。"""
    server = FakeEmbedServer()
    index = _ready_index(tmp_path, server)
    server.width = 2
    with pytest.raises(EmbeddingError, match="長さ"):
        index.search("地図", TOOLS, 0.5)


def test_no_tools_builds_nothing(tmp_path):
    """ツールがなければ問い合わせない。"""
    server = FakeEmbedServer()
    _ready_index(tmp_path, server, {})
    assert server.inputs == []


def test_cache_ignores_other_model_and_broken_file(tmp_path, caplog):
    """別のモデルの保存分は使わない。壊れたファイルは空として扱い、作り直させる。"""
    path = tmp_path / "vectors.npz"
    VectorCache(path, "embeddinggemma").save({"地図": np.array([1.0, 0.0], dtype=np.float32)})
    assert list(VectorCache(path, "embeddinggemma").load()) == ["地図"]
    assert VectorCache(path, "other").load() == {}
    path.write_bytes(b"broken")
    assert VectorCache(path, "embeddinggemma").load() == {}
    assert "作り直します" in caplog.text


def test_cache_save_failure_is_logged(tmp_path, caplog):
    """保存できなくても止まらない。"""
    (tmp_path / "file").write_text("x", encoding="utf-8")
    VectorCache(tmp_path / "file/vectors.npz", "embeddinggemma").save({"地図": np.array([1.0], dtype=np.float32)})
    assert "保存できませんでした" in caplog.text
