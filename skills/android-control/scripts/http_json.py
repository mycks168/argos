"""JSON を返す HTTP の呼び出しをまとめる。失敗は URL を含めた HttpJsonError にする。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

# Overpass は Accept のない要求や、ツール名だけの User-Agent を 406 で拒むため、アプリ名を名乗る。
USER_AGENT = "argos-android-control/1.0"


class HttpJsonError(Exception):
    """通信・HTTP・JSON の失敗。"""


def request_json(url: str, timeout_seconds: float, *, body: Any = None, token: str = "") -> Any:
    """GET（body なし）か POST（body を JSON で送る）をして、応答の JSON を返す。HTTP エラーでも本文の JSON を返す。"""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Accept", "*/*")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return _parse(url, response.read())
    except urllib.error.HTTPError as failure:
        return _parse(url, failure.read())
    except (OSError, TimeoutError) as failure:
        raise HttpJsonError(f"{url} につながりません: {failure}") from failure


def _parse(url: str, raw: bytes) -> Any:
    """応答本文を JSON として読む。"""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as failure:
        raise HttpJsonError(f"{url} の応答が JSON ではありません: {failure}") from failure
