"""HTTP で JSON を送る関数の型。

テストで差し替えられるよう、requests.post を引数で受け取る部品が使う。
"""

from __future__ import annotations

from typing import Protocol

import requests

from argos.value_types.json_types import JsonObject


class PostJson(Protocol):
    """JSON を送って応答を受け取る（requests.post と同じ呼び方）。"""

    def __call__(self, url: str, *, json: JsonObject, timeout: float) -> requests.Response:
        """url へ json を送り、応答を返す。"""
