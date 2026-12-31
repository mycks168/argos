"""設定を読み、ボットとしてログインして、送信の窓口を開く。"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import Callable
from pathlib import Path

from aiohttp import web

from chat_bridge.api import build_app
from chat_bridge.config import API_TOKEN_NAME, ConfigError, load_config, load_secrets
from chat_bridge.discord_connector import DiscordConnector
from chat_bridge.port import ChatConnector, ChatDisconnectedError, ChatRejectedError
from chat_bridge.sender import MessageSender

log = logging.getLogger(__name__)

CONFIG_DIRECTORY = Path("~/.config/argos/chat-bridge")
API_HOST = "127.0.0.1"
EXIT_DISCONNECTED = 1
# 設定を直すまで起動し直しても無駄なので、systemd に再起動させない終了コード。
EXIT_BAD_CONFIG = 2


async def serve(directory: Path, connect: Callable[[str], ChatConnector], stop: asyncio.Event) -> None:
    """stop が立つまで、送信の依頼を受ける。connect は、トークンから接続部品を作る。"""
    config = load_config(directory / "config.yaml")
    tokens = load_secrets(directory / "secrets.env", config.bots)
    connectors = {bot.name: connect(tokens[bot.token_env]) for bot in config.bots}
    runner = web.AppRunner(build_app(MessageSender(config, connectors), tokens[API_TOKEN_NAME]), access_log=None)
    try:
        for name, connector in connectors.items():
            await connector.open()
            log.info("ボットとしてログインしました: %s", name)
        await runner.setup()
        await web.TCPSite(runner, API_HOST, config.api_port).start()
        log.info("送信の依頼を待っています: http://%s:%d", API_HOST, config.api_port)
        await stop.wait()
    finally:
        await runner.cleanup()
        for connector in connectors.values():
            await connector.close()


async def run_until_signal(directory: Path, connect: Callable[[str], ChatConnector]) -> None:
    """停止の合図（SIGINT・SIGTERM）が来るまで動かす。"""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for received in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(received, stop.set)
    await serve(directory, connect, stop)


def main() -> int:
    """サービスを動かし、終了コードを返す。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    try:
        asyncio.run(run_until_signal(CONFIG_DIRECTORY.expanduser(), DiscordConnector))
    except (ConfigError, ChatRejectedError) as failure:
        log.error("設定を直してください: %s", failure)
        return EXIT_BAD_CONFIG
    except (ChatDisconnectedError, OSError) as failure:
        log.error("起動できませんでした: %s", failure)
        return EXIT_DISCONNECTED
    return 0
