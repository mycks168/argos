"""投稿を受け取るボットごとに、受信から読み上げ・返信までを組み立てて動かす。"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from chat_bridge.announcer import Announcer, AnnounceRule
from chat_bridge.argos_client import ArgosClient
from chat_bridge.config import Bot, BridgeConfig
from chat_bridge.connection_watch import ConnectionWatch
from chat_bridge.consultation import AnsweringBot, ConsultationDesk
from chat_bridge.inbox import Inbox, InboxParts
from chat_bridge.port import ChatConnector
from chat_bridge.state_files import AuditLog, CursorFile
from chat_bridge.triage import TriageRule

PURGE_INTERVAL_SECONDS = 24 * 60 * 60.0
PRIVATE_DIRECTORY_MODE = 0o700


def local_now() -> datetime:
    """この機械の時間帯での今の時刻を返す。"""
    return datetime.now().astimezone()


@dataclass(frozen=True)
class ReceivingParts:
    """受信する全ボットで共に使う部品。connectors はログイン済みであること。"""

    config: BridgeConfig
    connectors: Mapping[str, ChatConnector]
    argos: ArgosClient
    state_directory: Path


def receiving_jobs(parts: ReceivingParts) -> list[Coroutine[None, None, None]]:
    """動かし続ける仕事を、受信するボットの分だけ作る。"""
    bots = [bot for bot in parts.config.bots if parts.config.is_receiving(bot)]
    if not bots:
        return []
    parts.state_directory.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
    audit = AuditLog(parts.state_directory)
    announcer = Announcer(parts.argos, AnnounceRule.from_config(parts.config), local_now)
    cursors = CursorFile(parts.state_directory / "cursor.json")
    jobs = [_purge_daily(audit)]
    for bot in bots:
        connector = parts.connectors[bot.name]
        desk = None
        if bot.slot is not None:
            desk = ConsultationDesk(AnsweringBot.from_config(parts.config, bot, bot.slot, connector), parts.argos, audit)
            jobs.append(desk.run())
        watch = ConnectionWatch(bot.name, parts.argos)
        inbox = Inbox(InboxParts(connector, announcer, desk, cursors, watch), _triage_rule(parts, bot), local_now)
        jobs += [inbox.run(), connector.receive(inbox)]
    return jobs


def _triage_rule(parts: ReceivingParts, bot: Bot) -> TriageRule:
    """ボットの番号と設定から、投稿の分け方を決める。"""
    peer_ids = frozenset(peer.user_id for peer in parts.config.peer_bots)
    own_ids = frozenset(connector.user_id for connector in parts.connectors.values())
    return TriageRule(
        bot_id=parts.connectors[bot.name].user_id,
        argos_bot_ids=own_ids | peer_ids,
        peer_ids=peer_ids,
        read_aloud_channel_ids=parts.config.read_aloud_channel_ids(bot),
    )


async def _purge_daily(audit: AuditLog) -> None:
    """起動したときと、1日ごとに、古い記録を消す。"""
    while True:
        audit.purge(local_now().date())
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
