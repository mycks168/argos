"""Discord の接続部品のテスト。Discord へはつながない。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest
from conftest import post_of

from chat_bridge.discord_connector import DiscordConnector, build_client
from chat_bridge.port import (
    ChatDisconnectedError,
    ChatError,
    ChatRejectedError,
    ChatTimeoutError,
    IncomingPost,
    RepliedPost,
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


def test_only_receiving_bot_asks_for_posts() -> None:
    """投稿を読む権限は、受け取るボットだけが求める。"""

    async def scenario() -> None:
        """両方のクライアントを作る。"""
        assert build_client(False).intents == discord.Intents.none()
        intents = build_client(True).intents
        assert (intents.message_content, intents.guild_messages, intents.dm_messages) == (True, True, True)

    asyncio.run(scenario())


class Listener:
    """受け取ったものを、届いた順に残す。"""

    def __init__(self) -> None:
        """何も届いていない状態で始める。"""
        self.events: list[IncomingPost | str] = []

    def on_post(self, post: IncomingPost) -> None:
        """投稿を残す。"""
        self.events.append(post)

    def on_connected(self) -> None:
        """つながったことを残す。"""
        self.events.append("connected")

    def on_disconnected(self) -> None:
        """切れたことを残す。"""
        self.events.append("disconnected")


def _message(**changes: object) -> MagicMock:
    """サーバーのチャンネルに書かれた、ふつうの投稿。"""
    message = MagicMock(
        spec=discord.Message, id=500, type=discord.MessageType.default, clean_content="@家 天気は？", raw_mentions=[1],
        attachments=[], stickers=[], reference=None, created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    message.channel = SimpleNamespace(id=100)
    message.author = SimpleNamespace(id=200, display_name="はなちゃん", bot=False)
    message.guild = SimpleNamespace(me=SimpleNamespace(id=1, display_name="家"))
    message.configure_mock(**changes)
    return message


def _received(*messages: MagicMock) -> list[IncomingPost | str]:
    """つながってから投稿が届き、切れて戻るまでを流し、受け取ったものを返す。"""
    client = MagicMock(user=SimpleNamespace(id=1, display_name="ARGOS"))
    handlers: dict[str, Callable[..., Awaitable[None]]] = {}
    client.event.side_effect = lambda handler: handlers.update({handler.__name__: handler})

    async def connect() -> None:
        """Discord から届く順に、受け口を呼ぶ。"""
        await handlers["on_ready"]()
        for message in messages:
            await handlers["on_message"](message)
        await handlers["on_disconnect"]()
        await handlers["on_resumed"]()

    client.connect = connect
    listener = Listener()
    asyncio.run(DiscordConnector("token", client).receive(listener))
    return listener.events


def test_receives_posts_and_connection_changes() -> None:
    """人が書いた投稿と接続の変化を伝え、参加のお知らせなどは捨てる。"""
    events = _received(_message(), _message(type=discord.MessageType.new_member))
    assert events == [
        "connected",
        IncomingPost(
            "500", "100", "200", "はなちゃん", "天気は？", datetime(2026, 1, 1, tzinfo=UTC), mentioned_ids=frozenset({"1"})
        ),
        "disconnected",
        "connected",
    ]


def test_direct_reply_with_attachments() -> None:
    """個人宛て・返信・添付を、共通の形に直す。"""
    notice = _message(author=SimpleNamespace(id=1))
    attachments = [SimpleNamespace(content_type="image/png"), SimpleNamespace(content_type=None)]
    message = _message(
        guild=None, clean_content="了解", raw_mentions=[], type=discord.MessageType.reply,
        reference=SimpleNamespace(resolved=notice), attachments=attachments, stickers=[object()],
    )
    post = _received(message)[1]
    assert isinstance(post, IncomingPost)
    assert (post.is_direct, post.is_reply, post.replied) == (True, True, RepliedPost("1", False))
    assert (post.text, post.attachments) == ("了解", ("image", "file", "sticker"))


@pytest.mark.parametrize(
    ("failure", "expected", "reason"),
    [
        (discord.PrivilegedIntentsRequired(None), ChatRejectedError, "Message Content Intent"),
        (OSError(), ChatDisconnectedError, "受け取れなく"),
    ],
)
def test_translates_receive_failure(failure: Exception, expected: type[ChatError], reason: str) -> None:
    """設定を直すべき失敗と、つなぎ直せば直る失敗を分ける。"""
    client = MagicMock(connect=AsyncMock(side_effect=failure))
    with pytest.raises(expected, match=reason):
        asyncio.run(DiscordConnector("token", client).receive(Listener()))


def test_user_id_needs_login() -> None:
    """自分の番号は、ログインしたあとに使える。"""
    assert DiscordConnector("token", MagicMock(user=SimpleNamespace(id=1))).user_id == "1"
    with pytest.raises(ChatDisconnectedError):
        _ = DiscordConnector("token", MagicMock(user=None)).user_id


def test_replies_and_marks_the_post() -> None:
    """返信先の人だけを呼び出して返信し、届かなかった投稿に印を付ける。"""
    client = MagicMock()
    message = client.get_partial_messageable.return_value.get_partial_message.return_value
    message.reply, message.add_reaction = AsyncMock(), AsyncMock()

    async def scenario() -> None:
        """返信と印を続ける。"""
        connector = DiscordConnector("token", client)
        await connector.reply(post_of(), "晴れだよ")
        await connector.mark_undelivered(post_of())

    asyncio.run(scenario())
    client.get_partial_messageable.assert_called_with(100)
    client.get_partial_messageable.return_value.get_partial_message.assert_called_with(500)
    assert message.reply.await_args.args == ("晴れだよ",)
    mentions = message.reply.await_args.kwargs["allowed_mentions"]
    assert (mentions.everyone, mentions.users, mentions.replied_user) == (False, False, True)
    message.add_reaction.assert_awaited_once_with("⚠️")


@pytest.mark.parametrize("failure", [None, OSError()])
def test_typing_never_blocks_answer(failure: Exception | None) -> None:
    """入力中を出せなくても、中の処理は進む。出せたら、終わりに消す。"""
    client = MagicMock()
    indicator = client.get_partial_messageable.return_value.typing.return_value
    indicator.__aenter__ = AsyncMock(side_effect=failure)
    indicator.__aexit__ = AsyncMock(return_value=None)

    async def scenario() -> str:
        """入力中を出しながら進む。"""
        async with DiscordConnector("token", client).typing(post_of()):
            return "進んだ"

    assert asyncio.run(scenario()) == "進んだ"
    assert indicator.__aexit__.await_count == (1 if failure is None else 0)


def test_reads_missed_posts_in_order() -> None:
    """新しい順に取り出した投稿を、古い順に直して返す。投稿がなければ位置は 0。"""
    client = MagicMock()
    stored = [_message(id=502), _message(id=501, type=discord.MessageType.pins_add), _message(id=500)]
    calls: list[dict[str, object]] = []

    def history(**options: object) -> AsyncIterator[MagicMock]:
        """用意した投稿を返す。"""
        calls.append(options)

        async def items() -> AsyncIterator[MagicMock]:
            """1件ずつ返す。"""
            for message in stored:
                yield message

        return items()

    client.get_partial_messageable.return_value.history = history

    async def scenario() -> None:
        """続きと、最後の位置を取る。"""
        connector = DiscordConnector("token", client)
        assert [post.post_id for post in await connector.posts_after("100", "499")] == ["500", "502"]
        assert await connector.latest_post_id("100") == "502"
        stored.clear()
        assert await connector.latest_post_id("100") == "0"

    asyncio.run(scenario())
    assert calls[0] == {"limit": 100, "after": discord.Object(499), "oldest_first": False}
