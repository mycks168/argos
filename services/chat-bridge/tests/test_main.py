"""起動から停止までのテスト。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
from pathlib import Path
from unittest.mock import AsyncMock

import aiohttp
import pytest
from conftest import CONFIG_TEXT, RECEIVING_CONFIG_TEXT, SECRETS_TEXT, FakeConnector, until, write_private

from chat_bridge import main as main_module
from chat_bridge.config import ConfigError
from chat_bridge.discord_connector import DiscordConnector
from chat_bridge.port import ChatDisconnectedError, ChatRejectedError


def _directories(config_directory: Path, config_text: str) -> tuple[main_module.Directories, int]:
    """空いているポートで待つ設定を書き、置き場所とポートを返す。"""
    with socket.create_server(("127.0.0.1", 0)) as reserved:
        port = reserved.getsockname()[1]
    write_private(config_directory / "config.yaml", f"api_port: {port}\n{config_text}")
    write_private(config_directory / "secrets.env", f"{SECRETS_TEXT}ARGOS_DASHBOARD_TOKEN=argos-token\n")
    return main_module.Directories(config_directory, config_directory / "state"), port


@pytest.mark.parametrize(("config_text", "is_receiving"), [(CONFIG_TEXT, False), (RECEIVING_CONFIG_TEXT, True)])
def test_serves_until_signal(
    config_directory: Path, connector: FakeConnector, config_text: str, is_receiving: bool
) -> None:
    """ログインして依頼を受け、要るときだけ投稿も受け取り、停止の合図で接続を閉じる。"""
    directories, port = _directories(config_directory, config_text)
    connections: list[tuple[str, bool]] = []

    def connect(token: str, receives: bool) -> FakeConnector:
        """渡されたものを残し、偽の接続部品を返す。"""
        connections.append((token, receives))
        return connector

    async def scenario() -> None:
        """起動を待って稼働を確かめ、止める。"""
        running = asyncio.create_task(main_module.run_until_signal(directories, connect))
        async with aiohttp.ClientSession() as session:
            for _ in range(100):
                try:
                    async with session.get(f"http://127.0.0.1:{port}/healthz") as response:
                        assert response.status == 200
                        break
                except aiohttp.ClientConnectorError:
                    await asyncio.sleep(0.02)
        assert connector.is_open
        await until(lambda: (connector.listener is not None) is is_receiving)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(running, timeout=5)

    asyncio.run(scenario())
    assert connections == [("bot-token", is_receiving)]
    assert not connector.is_open


def test_stops_when_receiving_fails(config_directory: Path, connector: FakeConnector) -> None:
    """受信できなくなったら、投稿を失い続けないよう全体を終える。"""
    directories, _port = _directories(config_directory, RECEIVING_CONFIG_TEXT)
    connector.receive_failure = ChatRejectedError("権限")
    with pytest.raises(ChatRejectedError, match="権限"):
        asyncio.run(main_module.serve(directories, lambda _token, _receives: connector, asyncio.Event()))
    assert not connector.is_open


def test_stops_when_receiving_ends(config_directory: Path, connector: FakeConnector, monkeypatch: pytest.MonkeyPatch) -> None:
    """受信が失敗なしに終わっても、つなぎ直すために全体を終える。"""
    directories, _port = _directories(config_directory, RECEIVING_CONFIG_TEXT)
    monkeypatch.setattr(connector, "receive", AsyncMock())
    with pytest.raises(ChatDisconnectedError, match="終わりました"):
        asyncio.run(main_module.serve(directories, lambda _token, _receives: connector, asyncio.Event()))


def test_connects_to_discord() -> None:
    """本番では Discord の接続部品を使う。"""

    async def scenario() -> None:
        """作って閉じる。"""
        connector = main_module.connect_discord("token", True)
        assert isinstance(connector, DiscordConnector)
        await connector.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("failure", "code"), [(None, 0), (ConfigError("誤り"), 2), (ChatDisconnectedError("切断"), 1)])
def test_exit_code_tells_whether_restart_helps(
    monkeypatch: pytest.MonkeyPatch, failure: Exception | None, code: int
) -> None:
    """設定の誤りと、つなぎ直せば直る失敗を、終了コードで分ける。"""

    async def run(*_arguments: object) -> None:
        """決めた失敗を起こす。"""
        if failure is not None:
            raise failure

    monkeypatch.setattr(main_module, "run_until_signal", run)
    assert main_module.main() == code
