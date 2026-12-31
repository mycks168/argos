"""Discord の接続部品。discord.py の型と例外を、ここから外へ出さない。"""

from __future__ import annotations

import asyncio
import secrets

import aiohttp
import discord

from chat_bridge.port import (
    ChatDisconnectedError,
    ChatError,
    ChatRejectedError,
    ChatTimeoutError,
    SendTarget,
)

SEND_TIMEOUT_SECONDS = 10.0
LOGIN_TIMEOUT_SECONDS = 30.0
# Discord が受け付ける nonce は25文字まで。
NONCE_BYTES = 12


class DiscordConnector:
    """1つの Discord ボットとして投稿する。"""

    def __init__(self, token: str, client: discord.Client | None = None) -> None:
        """ボットのトークンを受け取る。client はテストで差し替える。"""
        self._token = token
        # 投稿するだけなら、イベントの受信（intents）は要らない。
        self._client = client or discord.Client(intents=discord.Intents.none())

    async def open(self) -> None:
        """ボットとしてログインする。"""
        try:
            async with asyncio.timeout(LOGIN_TIMEOUT_SECONDS):
                await self._client.login(self._token)
        except discord.LoginFailure as failure:
            raise ChatRejectedError("Discord がボットのトークンを受け付けませんでした") from failure
        except (TimeoutError, OSError, aiohttp.ClientError, discord.DiscordException) as failure:
            raise ChatDisconnectedError(f"Discord にログインできませんでした: {failure!r}") from failure

    async def close(self) -> None:
        """接続を閉じる。"""
        await self._client.close()

    async def send(self, target: SendTarget, text: str) -> str:
        """送り先へ投稿し、投稿の番号を返す。"""
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                channel = await self._channel(target)
                message = await channel.send(
                    text,
                    # 本文に @everyone などが入っていても、一斉に呼び出さない。
                    allowed_mentions=discord.AllowedMentions.none(),
                    # discord.py は失敗すると自動で送り直す。同じ nonce なら、Discord が二重の投稿をまとめる。
                    nonce=secrets.token_hex(NONCE_BYTES),
                )
        except (TimeoutError, OSError, aiohttp.ClientError, discord.DiscordException) as failure:
            raise _chat_error(failure) from failure
        return str(message.id)

    async def _channel(self, target: SendTarget) -> discord.abc.Messageable:
        """投稿先を用意する。"""
        if target.kind == "user":
            return await self._client.fetch_user(int(target.chat_id))
        return self._client.get_partial_messageable(int(target.chat_id))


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
