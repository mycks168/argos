"""Discord の接続部品。discord.py の型と例外を、ここから外へ出さない。"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

import aiohttp
import discord

from chat_bridge.port import (
    AttachmentKind,
    ChatDisconnectedError,
    ChatError,
    ChatListener,
    ChatRejectedError,
    ChatTimeoutError,
    IncomingPost,
    RepliedPost,
    SendTarget,
)

log = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 10.0
LOGIN_TIMEOUT_SECONDS = 30.0
# Discord が受け付ける nonce は25文字まで。
NONCE_BYTES = 12
# 長く止まっていたあとに、画面が通知で埋まらないようにするための上限。
MISSED_POSTS_LIMIT = 100
UNDELIVERED_MARK = "⚠️"
# 参加やピン留めのお知らせも投稿として届くので、人が書いたものだけを選ぶ。
WRITTEN_TYPES = frozenset({discord.MessageType.default, discord.MessageType.reply})
FAILURES = (TimeoutError, OSError, aiohttp.ClientError, discord.DiscordException)


def build_client(is_receiving: bool) -> discord.Client:
    """Discord のクライアントを作る。投稿するだけのボットは、投稿を受け取る権限を求めない。"""
    intents = discord.Intents.none()
    if is_receiving:
        intents.guilds = True
        intents.guild_messages = True
        intents.dm_messages = True
        intents.message_content = True
    return discord.Client(intents=intents)


class DiscordConnector:
    """1つの Discord ボットとして投稿し、投稿を受け取る。"""

    def __init__(self, token: str, client: discord.Client) -> None:
        """ボットのトークンと、build_client で作ったクライアントを受け取る。"""
        self._token = token
        self._client = client

    @property
    def user_id(self) -> str:
        """ボット自身のアカウントの番号。"""
        if self._client.user is None:
            raise ChatDisconnectedError("Discord にログインしていません")
        return str(self._client.user.id)

    async def open(self) -> None:
        """ボットとしてログインする。"""
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT_SECONDS):
                await self._client.login(self._token)
        except discord.LoginFailure as failure:
            raise ChatRejectedError("Discord がボットのトークンを受け付けませんでした") from failure
        except FAILURES as failure:
            raise ChatDisconnectedError(f"Discord にログインできませんでした: {failure!r}") from failure

    async def close(self) -> None:
        """接続を閉じる。"""
        await self._client.close()

    async def receive(self, listener: ChatListener) -> None:
        """閉じるまで投稿を受け取り続ける。切れたら、discord.py が自動でつなぎ直す。"""

        async def on_message(message: discord.Message) -> None:
            """投稿を共通の形にして渡す。"""
            if message.type in WRITTEN_TYPES:
                listener.on_post(self._incoming(message))

        async def on_ready() -> None:
            """つながった。切れていた間の投稿は届かないので、取り出し直しが要る。"""
            listener.on_connected()

        async def on_resumed() -> None:
            """続きからつながった。"""
            listener.on_connected()

        async def on_disconnect() -> None:
            """切れた。"""
            listener.on_disconnected()

        for handler in (on_message, on_ready, on_resumed, on_disconnect):
            self._client.event(handler)
        try:
            await self._client.connect()
        except discord.PrivilegedIntentsRequired as failure:
            raise ChatRejectedError("Discord の開発者画面で、Message Content Intent を有効にしてください") from failure
        except FAILURES as failure:
            raise ChatDisconnectedError(f"Discord から投稿を受け取れなくなりました: {failure!r}") from failure

    async def send(self, target: SendTarget, text: str) -> str:
        """送り先へ投稿し、投稿の番号を返す。"""
        with _translated_failures():
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                channel = await self._channel(target)
                message = await channel.send(
                    text,
                    # 本文に @everyone などが入っていても、一斉に呼び出さない。
                    allowed_mentions=discord.AllowedMentions.none(),
                    # discord.py は失敗すると自動で送り直す。同じ nonce なら、Discord が二重の投稿をまとめる。
                    nonce=secrets.token_hex(NONCE_BYTES),
                )
        return str(message.id)

    async def reply(self, post: IncomingPost, text: str) -> None:
        """投稿へ返信する。呼び出すのは、返信先の人だけ。"""
        mentions = discord.AllowedMentions(everyone=False, users=False, roles=False, replied_user=True)
        with _translated_failures():
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await self._message(post).reply(text, allowed_mentions=mentions, nonce=secrets.token_hex(NONCE_BYTES))

    async def mark_undelivered(self, post: IncomingPost) -> None:
        """投稿に警告のリアクションを付ける。"""
        with _translated_failures():
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await self._message(post).add_reaction(UNDELIVERED_MARK)

    @asynccontextmanager
    async def typing(self, post: IncomingPost) -> AsyncIterator[None]:
        """答えを待つ間、「入力中」を出しておく。"""
        indicator = self._client.get_partial_messageable(int(post.channel_id)).typing()
        try:
            await indicator.__aenter__()
        except FAILURES as failure:
            log.info("入力中を出せませんでした: %r", failure)
            yield
            return
        try:
            yield
        finally:
            await indicator.__aexit__(None, None, None)

    async def latest_post_id(self, channel_id: str) -> str:
        """チャンネルの最後の投稿の番号を返す。"""
        messages = await self._history(channel_id, limit=1, after=None)
        return str(messages[0].id) if messages else "0"

    async def posts_after(self, channel_id: str, post_id: str) -> list[IncomingPost]:
        """ある投稿より後の投稿を、古い順に返す。"""
        messages = await self._history(channel_id, limit=MISSED_POSTS_LIMIT, after=discord.Object(int(post_id)))
        return [self._incoming(message) for message in reversed(messages) if message.type in WRITTEN_TYPES]

    async def _history(self, channel_id: str, limit: int, after: discord.Object | None) -> list[discord.Message]:
        """チャンネルの投稿を、新しい順に取り出す。"""
        with _translated_failures():
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                channel = self._client.get_partial_messageable(int(channel_id))
                return [message async for message in channel.history(limit=limit, after=after, oldest_first=False)]

    def _message(self, post: IncomingPost) -> discord.PartialMessage:
        """返信やリアクションの相手になる投稿を用意する。"""
        return self._client.get_partial_messageable(int(post.channel_id)).get_partial_message(int(post.post_id))

    def _incoming(self, message: discord.Message) -> IncomingPost:
        """Discord の投稿を共通の形にする。"""
        own = message.guild.me if message.guild is not None else self._client.user
        own_mention = f"@{own.display_name}" if own is not None else ""
        # mentions には返信先の人も入る。知らせへの返事を相談と取り違えないよう、本文に書かれた分だけを見る。
        mentioned_ids = frozenset(str(user_id) for user_id in message.raw_mentions)
        is_mentioned = own is not None and str(own.id) in mentioned_ids
        return IncomingPost(
            post_id=str(message.id),
            channel_id=str(message.channel.id),
            author_id=str(message.author.id),
            author_name=message.author.display_name,
            text=(message.clean_content.replace(own_mention, "") if is_mentioned else message.clean_content).strip(),
            created_at=message.created_at,
            is_author_bot=message.author.bot,
            is_direct=message.guild is None,
            mentioned_ids=mentioned_ids,
            attachments=_attachment_kinds(message),
            is_reply=message.type is discord.MessageType.reply,
            replied=_replied_post(message),
        )

    async def _channel(self, target: SendTarget) -> discord.abc.Messageable:
        """投稿先を用意する。"""
        if target.kind == "user":
            return await self._client.fetch_user(int(target.chat_id))
        return self._client.get_partial_messageable(int(target.chat_id))


def _attachment_kinds(message: discord.Message) -> tuple[AttachmentKind, ...]:
    """添付とスタンプの種類を返す。"""
    kinds: list[AttachmentKind] = [
        "image" if (attachment.content_type or "").startswith("image/") else "file" for attachment in message.attachments
    ]
    if message.stickers:
        kinds.append("sticker")
    return tuple(kinds)


def _replied_post(message: discord.Message) -> RepliedPost | None:
    """返信先の投稿を返す。返信でないか、返信先が消えていれば None。"""
    resolved = message.reference.resolved if message.reference is not None else None
    if not isinstance(resolved, discord.Message):
        return None
    return RepliedPost(str(resolved.author.id), resolved.type is discord.MessageType.reply)


@contextmanager
def _translated_failures() -> Iterator[None]:
    """discord.py の例外を、共通の失敗に直す。"""
    try:
        yield
    except FAILURES as failure:
        raise _chat_error(failure) from failure


def _chat_error(failure: Exception) -> ChatError:
    """投稿の失敗を、届いていないと言い切れるかどうかで分ける。"""
    if isinstance(failure, aiohttp.ClientConnectorError):
        return ChatDisconnectedError("Discord につながりませんでした")
    if isinstance(failure, discord.HTTPException) and not isinstance(failure, discord.DiscordServerError):
        return ChatRejectedError(_rejected_reason(failure))
    return ChatTimeoutError("Discord から返事がなく、届いたか分かりません")


def _rejected_reason(failure: discord.HTTPException) -> str:
    """Discord が断った理由を、設定を直す手がかりになる文にする。"""
    if isinstance(failure, discord.Forbidden):
        return "ボットに投稿の権限がないか、相手がメッセージを受け取らない設定です"
    if isinstance(failure, discord.NotFound):
        return "送り先が見つかりません"
    return f"Discord が投稿を受け付けませんでした（HTTP {failure.status}）"
