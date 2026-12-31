"""ARGOS 本体への通知と相談。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus

import aiohttp

from chat_bridge.config import Slot

NOTICE_TIMEOUT_SECONDS = 10.0
CONNECT_TIMEOUT_SECONDS = 10.0
# 長い作業も頼めるので、答えは長く待つ。
ANSWER_TIMEOUT_SECONDS = 30 * 60.0
NOTICE_SOURCE = "chat-bridge"


class ArgosError(Exception):
    """本体に届かなかったか、本体が失敗を返した。"""


class ArgosBusyError(ArgosError):
    """スロットが前の依頼を処理している。相談は渡っていない。"""


class ArgosLockedError(ArgosError):
    """本体が本人確認を待っている。相談は渡っていない。"""


@dataclass(frozen=True)
class Notice:
    """本体に出す知らせ。is_spoken なら、通知音を鳴らして読み上げる。"""

    title: str
    text: str
    is_spoken: bool


class ArgosClient:
    """本体の HTTP の窓口を呼ぶ。"""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        """接続と、本体の URL・トークンを受け取る。"""
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}

    async def notify(self, notice: Notice) -> None:
        """知らせを出す。"""
        payload: dict[str, str | bool] = {
            "type": "notification",
            "title": notice.title,
            "text": notice.text,
            "source": NOTICE_SOURCE,
            "sound": notice.is_spoken,
            "speak": notice.is_spoken,
        }
        url = f"{self._base_url}/api/events"
        timeout = aiohttp.ClientTimeout(total=NOTICE_TIMEOUT_SECONDS)
        try:
            async with self._session.post(url, json=payload, headers=self._headers, timeout=timeout) as response:
                _require_success(response)
        except (TimeoutError, aiohttp.ClientError) as failure:
            raise ArgosError(f"本体に知らせを渡せませんでした（{url}）: {failure!r}") from failure

    async def ask(self, slot: Slot, text: str, turn_id: str) -> str:
        """スロットに相談し、答えの全文を返す。turn_id が同じ相談は、本体が1度しか受け取らない。"""
        url = f"{self._base_url}/api/terminal/turn"
        query = {"name": slot.name, "provider": slot.provider, "input_mode": "relay"}
        headers = {
            **self._headers,
            "Accept": "text/event-stream",
            "Content-Type": "text/plain; charset=utf-8",
            "X-Argos-Turn-Id": turn_id,
        }
        timeout = aiohttp.ClientTimeout(total=ANSWER_TIMEOUT_SECONDS, sock_connect=CONNECT_TIMEOUT_SECONDS)
        try:
            async with self._session.post(
                url, params=query, data=text.encode(), headers=headers, timeout=timeout
            ) as response:
                _require_success(response)
                return await _read_answer(response.content.iter_any())
        except (TimeoutError, aiohttp.ClientError, ValueError) as failure:
            raise ArgosError(f"本体から答えを受け取れませんでした（{url}）: {failure!r}") from failure


def _require_success(response: aiohttp.ClientResponse) -> None:
    """本体が受け付けなければ ArgosError にする。"""
    if response.status >= HTTPStatus.BAD_REQUEST:
        raise ArgosError(f"本体が受け付けませんでした（{response.url.path}）: HTTP {response.status}")


async def _read_answer(chunks: AsyncIterator[bytes]) -> str:
    """SSE を読み、done の答えを返す。error なら、その種類の例外にする。"""
    async for line in _lines(chunks):
        if not line.startswith(b"data:"):
            continue
        event = json.loads(line.removeprefix(b"data:"))
        if event.get("event") == "done":
            return str(event.get("text", ""))
        if event.get("event") == "error":
            kinds = {"busy": ArgosBusyError, "locked": ArgosLockedError}
            raise kinds.get(event.get("code"), ArgosError)(f"本体が失敗を返しました: {event.get('message', '')}")
    raise ArgosError("本体の答えが途中で切れました")


async def _lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """届いた分を行に組み立てる。aiohttp の readline は長い行で失敗し、長い答えを受け取れないため使わない。"""
    buffered = b""
    async for chunk in chunks:
        *complete, buffered = (buffered + chunk).split(b"\n")
        for line in complete:
            yield line
