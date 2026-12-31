"""起動から停止までのテスト。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
from pathlib import Path

import aiohttp
import pytest
from conftest import CONFIG_TEXT, FakeConnector, write_private

from chat_bridge import main as main_module
from chat_bridge.config import ConfigError
from chat_bridge.port import ChatDisconnectedError


def test_serves_until_signal(config_directory: Path, connector: FakeConnector) -> None:
    """ログインして依頼を受け、停止の合図で接続を閉じる。"""
    with socket.create_server(("127.0.0.1", 0)) as reserved:
        port = reserved.getsockname()[1]
    write_private(config_directory / "config.yaml", f"api_port: {port}\n{CONFIG_TEXT}")
    tokens: list[str] = []

    def connect(token: str) -> FakeConnector:
        """トークンを残し、偽の接続部品を返す。"""
        tokens.append(token)
        return connector

    async def scenario() -> None:
        """起動を待って稼働を確かめ、止める。"""
        running = asyncio.create_task(main_module.run_until_signal(config_directory, connect))
        async with aiohttp.ClientSession() as session:
            for _ in range(100):
                try:
                    async with session.get(f"http://127.0.0.1:{port}/healthz") as response:
                        assert response.status == 200
                        break
                except aiohttp.ClientConnectorError:
                    await asyncio.sleep(0.02)
        assert connector.is_open
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(running, timeout=5)

    asyncio.run(scenario())
    assert tokens == ["bot-token"]
    assert not connector.is_open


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
