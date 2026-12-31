"""宛先の名前から、送るボットと送り先を決めて投稿する。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from chat_bridge.config import BridgeConfig, Member
from chat_bridge.port import ChatConnector, SendTarget


class UnknownDestinationError(Exception):
    """設定にない宛先を指定された。"""


@dataclass(frozen=True)
class _Route:
    """宛先1つ分の、送るボットと送り先。"""

    bot: str
    target: SendTarget


class MessageSender:
    """宛先の名前で投稿する。どのチャットで届くかは、呼び出し元に見せない。"""

    def __init__(self, config: BridgeConfig, connectors: Mapping[str, ChatConnector]) -> None:
        """設定と、ボットの名前ごとの接続部品を受け取る。"""
        self._connectors = connectors
        self._routes = {item.name: _Route(item.bot, SendTarget("channel", item.channel_id)) for item in config.destinations}
        bot_types = {bot.name: bot.type for bot in config.bots}
        for member in config.members:
            self._routes[member.name] = _member_route(member, bot_types[member.message_bot])

    def destination_names(self) -> list[str]:
        """選べる宛先の名前を、設定の順に返す。"""
        return list(self._routes)

    async def send(self, destination: str, text: str) -> str:
        """宛先へ投稿し、投稿の番号を返す。"""
        route = self._routes.get(destination)
        if route is None:
            raise UnknownDestinationError(f"「{destination}」という宛先はありません")
        return await self._connectors[route.bot].send(route.target, text)


def _member_route(member: Member, bot_type: str) -> _Route:
    """メンバー個人への送り先を、送るボットと同じ種類のアカウントから決める。"""
    account = next(account for account in member.accounts if account.type == bot_type)
    return _Route(member.message_bot, SendTarget("user", account.user_id))
