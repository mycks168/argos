"""1つのボットに届いた投稿を、順番に、読み上げと相談へ振り分ける。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from chat_bridge.announcer import Announcer, is_old
from chat_bridge.connection_watch import ConnectionWatch
from chat_bridge.consultation import ConsultationDesk
from chat_bridge.port import ChatConnector, ChatError, IncomingPost
from chat_bridge.state_files import CursorFile
from chat_bridge.triage import TriageRule, triage

log = logging.getLogger(__name__)

CATCH_UP_RETRY_DELAYS_SECONDS = (5.0, 15.0, 60.0)


@dataclass(frozen=True)
class InboxParts:
    """振り分け先と、処理した位置の残し先。相談を受けないボットは desk がない。"""

    connector: ChatConnector
    announcer: Announcer
    desk: ConsultationDesk | None
    cursors: CursorFile
    watch: ConnectionWatch


class Inbox:
    """届いた投稿の受け口。つながるたびに、切れていた間の投稿を先に取り出す。"""

    def __init__(self, parts: InboxParts, rule: TriageRule, now: Callable[[], datetime]) -> None:
        """振り分け先と、分け方の決まり、今の時刻の取り方を受け取る。"""
        self._parts = parts
        self._rule = rule
        self._now = now
        # None は「つながったので、続きを取り出す」の合図。届いた投稿と同じ列に入れて、順番を保つ。
        self._arrivals: asyncio.Queue[IncomingPost | None] = asyncio.Queue()

    def on_post(self, post: IncomingPost) -> None:
        """届いた投稿を列に入れる。"""
        self._arrivals.put_nowait(post)

    def on_connected(self) -> None:
        """続きを取り出す合図を列に入れる。"""
        self._parts.watch.connected()
        self._arrivals.put_nowait(None)

    def on_disconnected(self) -> None:
        """切れていることを見張らせる。"""
        self._parts.watch.disconnected()

    async def run(self) -> None:
        """列の順に処理し続ける。"""
        while True:
            arrival = await self._arrivals.get()
            if arrival is not None:
                await self._handle(arrival)
                continue
            for channel_id in sorted(self._rule.read_aloud_channel_ids):
                await self._catch_up(channel_id)

    async def _catch_up(self, channel_id: str) -> None:
        """切れていた間の投稿を処理する。初めて動かすときは、過去の投稿を取り出さず、今の位置だけを覚える。"""
        for delay_seconds in (*CATCH_UP_RETRY_DELAYS_SECONDS, None):
            try:
                last_post_id = self._parts.cursors.get(channel_id)
                if last_post_id is None:
                    self._parts.cursors.advance(channel_id, await self._parts.connector.latest_post_id(channel_id))
                    return
                missed = await self._parts.connector.posts_after(channel_id, last_post_id)
                break
            except ChatError as failure:
                log.warning("続きの投稿を取り出せませんでした: チャンネル=%s: %s", channel_id, failure)
            if delay_seconds is None:
                return
            await asyncio.sleep(delay_seconds)
        for post in missed:
            await self._handle(post)

    async def _handle(self, post: IncomingPost) -> None:
        """投稿1件を処理し、読み上げるチャンネルなら位置を進める。"""
        is_tracked = post.channel_id in self._rule.read_aloud_channel_ids
        last_post_id = self._parts.cursors.get(post.channel_id) if is_tracked else None
        if last_post_id is not None and int(post.post_id) <= int(last_post_id):
            # 続きとして取り出した投稿が、あとから届いた。
            return
        try:
            await self._dispatch(post)
        except Exception:
            # 1件の失敗で止まると、起動し直すたびに同じ投稿で止まるので、次へ進む。
            log.exception("投稿の処理に失敗しました: 投稿=%s", post.post_id)
        if is_tracked:
            self._parts.cursors.advance(post.channel_id, post.post_id)

    async def _dispatch(self, post: IncomingPost) -> None:
        """読み上げるか、相談として受け付ける。"""
        handling = triage(post, self._rule)
        if handling == "read":
            await self._parts.announcer.announce(post, self._parts.connector)
        elif handling == "answer" and self._parts.desk is not None:
            if is_old(post, self._now()):
                # 時間がたった頼みごとを今から動かすと、思わぬことになるので、気づける印だけを付ける。
                await self._parts.connector.mark_undelivered(post)
                return
            await self._parts.desk.accept(post)
