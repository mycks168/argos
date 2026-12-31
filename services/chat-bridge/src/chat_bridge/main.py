"""設定を読み、ボットとしてログインして、送信の窓口と投稿の受信を動かす。"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from aiohttp import web

from chat_bridge.api import build_app
from chat_bridge.argos_client import ArgosClient
from chat_bridge.config import API_TOKEN_NAME, ARGOS_TOKEN_NAME, ConfigError, load_config, load_secrets
from chat_bridge.discord_connector import DiscordConnector, build_client
from chat_bridge.port import ChatConnector, ChatDisconnectedError, ChatRejectedError
from chat_bridge.receiving import ReceivingParts, receiving_jobs
from chat_bridge.sender import MessageSender

log = logging.getLogger(__name__)

CONFIG_DIRECTORY = Path("~/.config/argos/chat-bridge")
STATE_DIRECTORY = Path("~/.local/state/argos/chat-bridge")
API_HOST = "127.0.0.1"
EXIT_DISCONNECTED = 1
# 設定を直すまで起動し直しても無駄なので、systemd に再起動させない終了コード。
EXIT_BAD_CONFIG = 2

# トークンと、投稿を受け取るかどうかから、接続部品を作る関数。
Connect = Callable[[str, bool], ChatConnector]


@dataclass(frozen=True)
class Directories:
    """設定と、動いている間の記録の置き場所。"""

    config: Path
    state: Path


def connect_discord(token: str, is_receiving: bool) -> ChatConnector:
    """トークンから Discord の接続部品を作る。"""
    return DiscordConnector(token, build_client(is_receiving))


async def serve(directories: Directories, connect: Connect, stop: asyncio.Event) -> None:
    """stop が立つまで、送信の依頼と、届いた投稿を受ける。"""
    config = load_config(directories.config / "config.yaml")
    tokens = load_secrets(directories.config / "secrets.env", config.token_names())
    connectors = {bot.name: connect(tokens[bot.token_env], config.is_receiving(bot)) for bot in config.bots}
    runner = web.AppRunner(build_app(MessageSender(config, connectors), tokens[API_TOKEN_NAME]), access_log=None)
    async with aiohttp.ClientSession() as session:
        try:
            for name, connector in connectors.items():
                await connector.open()
                log.info("ボットとしてログインしました: %s", name)
            await runner.setup()
            await web.TCPSite(runner, API_HOST, config.api_port).start()
            log.info("送信の依頼を待っています: http://%s:%d", API_HOST, config.api_port)
            argos = ArgosClient(session, config.argos_url, tokens.get(ARGOS_TOKEN_NAME, ""))
            await _run_until_stopped(receiving_jobs(ReceivingParts(config, connectors, argos, directories.state)), stop)
        finally:
            await runner.cleanup()
            for connector in connectors.values():
                await connector.close()


async def _run_until_stopped(jobs: list[Coroutine[None, None, None]], stop: asyncio.Event) -> None:
    """止める合図まで仕事を動かす。1つでも終われば、受け取れない投稿が出るので、その失敗で全体を終える。"""
    stopping = asyncio.create_task(stop.wait())
    running = [asyncio.create_task(job) for job in jobs]
    try:
        await asyncio.wait([stopping, *running], return_when=asyncio.FIRST_COMPLETED)
        for job in running:
            if job.done():
                await job
                raise ChatDisconnectedError("投稿の受信が終わりました")
    finally:
        for task in (stopping, *running):
            task.cancel()
        await asyncio.gather(stopping, *running, return_exceptions=True)


async def run_until_signal(directories: Directories, connect: Connect) -> None:
    """停止の合図（SIGINT・SIGTERM）が来るまで動かす。"""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for received in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(received, stop.set)
    await serve(directories, connect, stop)


def main() -> int:
    """サービスを動かし、終了コードを返す。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    try:
        directories = Directories(CONFIG_DIRECTORY.expanduser(), STATE_DIRECTORY.expanduser())
        asyncio.run(run_until_signal(directories, connect_discord))
    except (ConfigError, ChatRejectedError) as failure:
        log.error("設定を直してください: %s", failure)
        return EXIT_BAD_CONFIG
    except (ChatDisconnectedError, OSError) as failure:
        log.error("起動できませんでした: %s", failure)
        return EXIT_DISCONNECTED
    return 0
