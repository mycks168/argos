"""文を ollama の埋め込みモデルでベクトルにする。ツールの候補探しで使う。"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import numpy.typing as npt
import requests

from argos.config.ollama_endpoint import OllamaEndpoint
from argos.value_types.http_types import PostJson

# 1行が1文。長さを1にそろえてあり、内積がそのまま近さになる。
Vectors = npt.NDArray[np.float32]


class EmbeddingError(Exception):
    """文をベクトルにできなかったことを、振り分けの記録に残す短い符号とともに伝える。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        """理由の符号（embed_timeout・embed_error）と、詳しい説明を受け取る。"""
        super().__init__(detail or reason)
        self.reason = reason


class EmbeddingClient:
    """ollama の /api/embed に問い合わせる。"""

    def __init__(self, endpoint: OllamaEndpoint, *, post: PostJson = requests.post) -> None:
        """問い合わせ先とモデルを受け取る。"""
        self._endpoint = endpoint
        self._url = endpoint.url.rstrip("/") + "/api/embed"
        self._post = post

    @property
    def model(self) -> str:
        """使う埋め込みモデルの名前。モデルが違うベクトルどうしは比べられない。"""
        return self._endpoint.model

    def embed(self, texts: Sequence[str], timeout_seconds: float | None = None) -> Vectors:
        """文の並びを、同じ順のベクトルにして返す。待ち時間の省略時は接続先の設定に従う。"""
        timeout = self._endpoint.timeout_seconds if timeout_seconds is None else timeout_seconds
        try:
            response = self._post(
                self._url,
                json={"model": self.model, "input": list(texts), "keep_alive": self._endpoint.keep_alive},
                timeout=timeout,
            )
            response.raise_for_status()
            data: object = response.json()
        except requests.Timeout as exc:
            raise EmbeddingError("embed_timeout", f"ベクトル化が時間内に終わりませんでした: url={self._url}") from exc
        except (requests.RequestException, ValueError) as exc:
            raise EmbeddingError("embed_error", f"ベクトル化に失敗しました: url={self._url} error={exc}") from exc
        return self._vectors(data, len(texts))

    def _vectors(self, data: object, count: int) -> Vectors:
        """応答からベクトルを取り出し、長さを1にそろえる。数や形が合わなければ EmbeddingError。"""
        rows = data.get("embeddings") if isinstance(data, dict) else None
        try:
            vectors = np.asarray(rows, dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise EmbeddingError("embed_error", f"ベクトルの形が正しくありません: url={self._url}") from exc
        if vectors.ndim != 2 or vectors.shape[0] != count:
            raise EmbeddingError("embed_error", f"ベクトルの数が合いません: url={self._url}")
        lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.all(np.isfinite(lengths)) or np.any(lengths == 0):
            raise EmbeddingError("embed_error", f"ベクトルの値が正しくありません: url={self._url}")
        return np.asarray(vectors / lengths, dtype=np.float32)
