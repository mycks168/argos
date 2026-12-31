"""送信の窓口のテスト。設定から偽の接続部品までを通す。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import FakeConnector

from chat_bridge.api import build_app
from chat_bridge.config import load_config
from chat_bridge.port import ChatRejectedError, ChatTimeoutError, SendTarget
from chat_bridge.sender import MessageSender

AUTH = {"Authorization": "Bearer api-token"}


@dataclass(frozen=True)
class Call:
    """窓口への1回の要求。body が None なら GET にする。"""

    path: str
    body: bytes | None = None
    headers: Mapping[str, str] = field(default_factory=lambda: AUTH)


def _message(destination: str, text: str) -> Call:
    """送信の要求を作る。"""
    return Call("/v1/messages", json.dumps({"destination": destination, "text": text}).encode())


def _call(directory: Path, connector: FakeConnector, call: Call) -> tuple[int, dict[str, object]]:
    """窓口を開いて1回呼び、状態と本文を返す。"""

    async def scenario() -> tuple[int, dict[str, object]]:
        """窓口を開いて呼ぶ。"""
        sender = MessageSender(load_config(directory / "config.yaml"), {"home": connector})
        async with TestClient(TestServer(build_app(sender, "api-token"))) as client:
            method = "GET" if call.body is None else "POST"
            response = await client.request(method, call.path, data=call.body, headers=call.headers)
            return response.status, await response.json()

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    ("destination", "name", "target"),
    [
        ("家族", "家族", SendTarget("channel", "100")),
        ("花子", "花子", SendTarget("user", "200")),
        ("お母さん", "花子", SendTarget("user", "200")),
    ],
)
def test_sends_to_channel_and_member(
    config_directory: Path, connector: FakeConnector, destination: str, name: str, target: SendTarget
) -> None:
    """宛先の名前か呼び方から、チャンネルか個人へ投稿し、設定の名前を返す。"""
    status, answer = _call(config_directory, connector, _message(destination, " ご飯だよ "))
    assert (status, answer) == (200, {"destination": name, "message_id": "300"})
    assert connector.sent == [(target, "ご飯だよ")]


def test_lists_destinations_in_config_order(config_directory: Path, connector: FakeConnector) -> None:
    """宛先とメンバーの名前と、呼び方を返す。"""
    answer = _call(config_directory, connector, Call("/v1/destinations"))
    assert answer == (200, {"destinations": ["家族", "花子", "お母さん"]})


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer 違う".encode().decode("latin-1")}])
def test_requires_token_except_health(
    config_directory: Path, connector: FakeConnector, headers: dict[str, str]
) -> None:
    """トークンがないか違えば断る。稼働の確認は、なくても答える。"""
    assert _call(config_directory, connector, Call("/v1/destinations", headers=headers))[0] == 401
    assert _call(config_directory, connector, Call("/healthz", headers={})) == (200, {"status": "ok"})


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (b"{}", "destination, text"),
        (b"broken", "本文"),
        ('{"destination": "家族", "text": " "}'.encode(), "text"),
        (('{"destination": "家族", "text": "' + "あ" * 2001 + '"}').encode(), "text"),
    ],
)
def test_rejects_wrong_input(config_directory: Path, connector: FakeConnector, body: bytes, field: str) -> None:
    """足りない・空・長すぎる入力は、項目名を示して断る。"""
    status, answer = _call(config_directory, connector, Call("/v1/messages", body))
    assert (status, answer) == (400, {"error": f"入力が不正です: {field}"})
    assert connector.sent == []


@pytest.mark.parametrize(
    ("destination", "failure", "expected"),
    [("知らない人", None, 404), ("家族", ChatRejectedError("権限"), 502), ("家族", ChatTimeoutError("不明"), 504)],
)
def test_reports_send_failure(
    config_directory: Path, connector: FakeConnector, destination: str, failure: Exception | None, expected: int
) -> None:
    """宛先がない・断られた・届いたか分からないを、別の状態で返す。"""
    connector.failure = failure
    assert _call(config_directory, connector, _message(destination, "x"))[0] == expected
