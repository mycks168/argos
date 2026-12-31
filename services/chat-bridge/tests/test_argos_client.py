"""本体の窓口を呼ぶ部品のテスト。偽の本体を実際に立てて確かめる。"""

from __future__ import annotations

import asyncio

import aiohttp
import pytest
from aiohttp.test_utils import TestServer
from conftest import FakeArgos, sse

from chat_bridge.argos_client import ArgosBusyError, ArgosClient, ArgosError, ArgosLockedError, Notice
from chat_bridge.config import Slot

SLOT = Slot(name="家", provider="antigravity")
CLOSED_URL = "http://127.0.0.1:1"


def _ask(argos: FakeArgos) -> str:
    """偽の本体に相談する。"""

    async def scenario() -> str:
        """本体を立てて呼ぶ。"""
        async with TestServer(argos.app()) as server, aiohttp.ClientSession() as session:
            return await ArgosClient(session, str(server.make_url("/")), "argos-token").ask(SLOT, "相談", "chat-1")

    return asyncio.run(scenario())


def test_asks_slot_and_returns_whole_answer() -> None:
    """スロットを指定して音声なしで相談し、とても長い答えも全文を受け取る。"""
    long_answer = "あ" * 200_000
    argos = FakeArgos(answers=[sse("text", delta="あ") + sse("done", text=long_answer)])
    assert _ask(argos) == long_answer
    query, text = argos.questions[0]
    assert text == "相談"
    assert query == {
        "name": "家", "provider": "antigravity", "input_mode": "relay", "turn_id": "chat-1", "accept": "text/event-stream",
    }


@pytest.mark.parametrize(
    ("answer", "status", "expected"),
    [
        (sse("error", message="処理中", code="busy"), 200, ArgosBusyError),
        (sse("error", message="確認", code="locked"), 200, ArgosLockedError),
        (sse("error", message="失敗"), 200, ArgosError),
        (sse("text", delta="途中"), 200, ArgosError),
        ("data: {壊れた\n", 200, ArgosError),
        ("", 409, ArgosError),
    ],
)
def test_translates_failed_answers(answer: str, status: int, expected: type[ArgosError]) -> None:
    """渡っていない失敗（処理中・ロック中）と、ほかの失敗を分ける。"""
    with pytest.raises(ArgosError) as caught:
        _ask(FakeArgos(answers=[answer], status=status))
    assert type(caught.value) is expected


def test_reports_unreachable_argos() -> None:
    """本体につながらないときは、どちらの窓口でも ArgosError にする。"""

    async def scenario() -> None:
        """閉じたポートを呼ぶ。"""
        async with aiohttp.ClientSession() as session:
            client = ArgosClient(session, CLOSED_URL, "argos-token")
            with pytest.raises(ArgosError, match="知らせ"):
                await client.notify(Notice("題", "文", True))
            with pytest.raises(ArgosError, match="答え"):
                await client.ask(SLOT, "相談", "chat-1")

    asyncio.run(scenario())
