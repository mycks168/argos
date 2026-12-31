"""家族の投稿を、本体の声と画面に出す。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from chat_bridge.argos_client import ArgosClient, ArgosError, Notice
from chat_bridge.config import BridgeConfig, QuietHours
from chat_bridge.phrasing import screen_text, spoken_text
from chat_bridge.port import ChatConnector, ChatError, IncomingPost

log = logging.getLogger(__name__)

RETRY_DELAYS_SECONDS = (5.0, 15.0, 60.0)
# これより古い投稿は、今さら声に出すと紛らわしいので、画面だけに出す。
SPOKEN_MAX_AGE = timedelta(minutes=30)


def is_old(post: IncomingPost, now: datetime) -> bool:
    """声に出したり答えたりするには古すぎる投稿かを返す。"""
    return now - post.created_at > SPOKEN_MAX_AGE


@dataclass(frozen=True)
class AnnounceRule:
    """読み上げの決まり。names は、アカウントの番号ごとの呼び名。"""

    names: Mapping[str, str]
    quiet_hours: tuple[QuietHours, ...]

    @classmethod
    def from_config(cls, config: BridgeConfig) -> AnnounceRule:
        """設定のメンバーと仲間のボットから、呼び名を集める。"""
        names = {account.user_id: member.name for member in config.members for account in member.accounts}
        names |= {peer.user_id: peer.name for peer in config.peer_bots}
        return cls(names, config.quiet_hours)


class Announcer:
    """投稿を本体に渡す。渡せなければ、書いた人が気づけるように印を付ける。"""

    def __init__(self, argos: ArgosClient, rule: AnnounceRule, now: Callable[[], datetime]) -> None:
        """本体の窓口と、読み上げの決まり、今の時刻（タイムゾーン付き）の取り方を受け取る。"""
        self._argos = argos
        self._rule = rule
        self._now = now

    async def announce(self, post: IncomingPost, connector: ChatConnector) -> None:
        """投稿を知らせる。"""
        notice = self._notice(post)
        if not notice.text:
            return
        if await self._deliver(notice):
            return
        try:
            await connector.mark_undelivered(post)
        except ChatError as failure:
            log.warning("届かなかった印を付けられませんでした: 投稿=%s: %s", post.post_id, failure)

    def _notice(self, post: IncomingPost) -> Notice:
        """声に出すかを決めて、知らせの文を作る。"""
        now = self._now()
        is_quiet = any(hours.contains(now.time()) for hours in self._rule.quiet_hours)
        is_spoken = not is_quiet and not is_old(post, now)
        name = self._rule.names.get(post.author_id, post.author_name)
        return Notice(f"{name}から", spoken_text(post) if is_spoken else screen_text(post), is_spoken)

    async def _deliver(self, notice: Notice) -> bool:
        """本体に渡せるまで、間を空けて試す。渡せたかを返す。"""
        for delay_seconds in (*RETRY_DELAYS_SECONDS, None):
            try:
                await self._argos.notify(notice)
                return True
            except ArgosError as failure:
                log.warning("投稿を知らせられませんでした: %s", failure)
            if delay_seconds is not None:
                await asyncio.sleep(delay_seconds)
        return False
