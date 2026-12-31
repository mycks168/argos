"""Discord の接続部品のテスト。Discord へはつながない。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest

from chat_bridge.discord_connector import DiscordConnector
from chat_bridge.port import (
    ChatDisconnectedError,
    ChatError,
    ChatRejectedError,
    ChatTimeoutError,
    SendTarget,
)

CHANNEL = SendTarget("channel", "100")


def _http_response(status: int) -> aiohttp.ClientResponse:
    """discord.py の例外に渡す、HTTP の応答の代わり。"""
    return cast(aiohttp.ClientResponse, SimpleNamespace(status=status, reason="理由"))


def _client(send: AsyncMock) -> MagicMock:
    """チャンネルでも個人でも、send で投稿するクライアント。"""
    client = MagicMock(login=AsyncMock(), close=AsyncMock(), fetch_user=AsyncMock())
    client.get_partial_messageable.return_value.send = send
    client.fetch_user.return_value.send = send
    return client


@pytest.mark.parametrize("target", [CHANNEL, SendTarget("user", "100")])
def test_sends_without_mass_mention(target: SendTarget) -> None:
    """チャンネルと個人へ、一斉呼び出しを無効にし、二重投稿を防ぐ番号を付けて投稿する。"""
    send = AsyncMock(return_value=SimpleNamespace(id=300))
    client = _client(send)
    assert asyncio.run(DiscordConnector("token", client).send(target, "ご飯だよ")) == "300"
    opened = client.fetch_user if target.kind == "user" else client.get_partial_messageable
    opened.assert_called_once_with(100)
    assert send.await_args is not None
    assert send.await_args.args == ("ご飯だよ",)
    assert send.await_args.kwargs["allowed_mentions"].everyone is False
    assert len(send.await_args.kwargs["nonce"]) == 24


@pytest.mark.parametrize(
    ("failure", "expected", "reason"),
    [
        (discord.Forbidden(_http_response(403), ""), ChatRejectedError, "権限"),
        (discord.NotFound(_http_response(404), ""), ChatRejectedError, "見つかりません"),
        (discord.HTTPException(_http_response(400), ""), ChatRejectedError, "HTTP 400"),
        (discord.DiscordServerError(_http_response(503), ""), ChatTimeoutError, "分かりません"),
        (TimeoutError(), ChatTimeoutError, "分かりません"),
        (aiohttp.ClientConnectorError(MagicMock(), OSError()), ChatDisconnectedError, "つながりません"),
    ],
)
def test_translates_send_failure(failure: Exception, expected: type[ChatError], reason: str) -> None:
    """Discord の失敗を、届いていないか、届いたか分からないかで分ける。"""
    with pytest.raises(expected, match=reason):
        asyncio.run(DiscordConnector("token", _client(AsyncMock(side_effect=failure))).send(CHANNEL, "x"))


def test_login_and_close() -> None:
    """トークンでログインし、閉じる。"""
    client = _client(AsyncMock())

    async def scenario() -> None:
        """開いて閉じる。"""
        connector = DiscordConnector("token", client)
        await connector.open()
        await connector.close()

    asyncio.run(scenario())
    client.login.assert_awaited_once_with("token")
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("failure", "expected"), [(discord.LoginFailure(), ChatRejectedError), (OSError(), ChatDisconnectedError)]
)
def test_translates_login_failure(failure: Exception, expected: type[ChatError]) -> None:
    """トークンの誤りと、つながらないことを分ける。"""
    client = _client(AsyncMock())
    client.login.side_effect = failure
    with pytest.raises(expected):
        asyncio.run(DiscordConnector("token", client).open())


def test_creates_client_by_default() -> None:
    """クライアントを渡さなければ、自分で作る。"""

    async def scenario() -> None:
        """ログインせずに閉じる。"""
        await DiscordConnector("token").close()

    asyncio.run(scenario())
