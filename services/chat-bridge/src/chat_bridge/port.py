"""チャットの接続部品に求める形と、接続部品が返す失敗の種類。"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

AttachmentKind = Literal["image", "file", "sticker"]


@dataclass(frozen=True)
class SendTarget:
    """送り先。channel はチャンネル、user は個人へのダイレクトメッセージ。chat_id はチャット側の番号。"""

    kind: Literal["channel", "user"]
    chat_id: str


@dataclass(frozen=True)
class RepliedPost:
    """返信先の投稿。is_reply は、その投稿自身も返信だったか。

    ボットの投稿は、知らせなら返信でなく、相談への答えなら返信になる。これで知らせへの返事を見分ける。
    """

    author_id: str
    is_reply: bool


@dataclass(frozen=True)
class IncomingPost:
    """チャットに書かれた投稿。text からは、受け取ったボットへのメンションを除いてある。"""

    post_id: str
    channel_id: str
    author_id: str
    author_name: str
    text: str
    created_at: datetime
    is_author_bot: bool = False
    is_direct: bool = False
    mentioned_ids: frozenset[str] = frozenset()
    attachments: tuple[AttachmentKind, ...] = ()
    is_reply: bool = False
    # 返信先が消えているなど、中身が分からなければ None。
    replied: RepliedPost | None = None


class ChatError(Exception):
    """チャットへ送れなかった。message は利用者への説明に使う。"""


class ChatRejectedError(ChatError):
    """チャットが受け付けなかった（権限がない、送り先がないなど）。届いていない。"""


class ChatDisconnectedError(ChatError):
    """チャットにつながらなかった。届いていない。"""


class ChatTimeoutError(ChatError):
    """時間内に終わらなかった。届いたか分からない。"""


class ChatListener(Protocol):
    """接続部品から、届いた投稿と接続の変化を受け取る側。"""

    def on_post(self, post: IncomingPost) -> None:
        """投稿が届いた。"""

    def on_connected(self) -> None:
        """受信を始めたか、切れたあとにつながり直した。"""

    def on_disconnected(self) -> None:
        """接続が切れた。つなぎ直しは接続部品が続ける。"""


class ChatConnector(Protocol):
    """1つのボットとして、チャットに投稿し、投稿を受け取る接続部品。"""

    @property
    def user_id(self) -> str:
        """ボット自身のアカウントの番号。ログインしたあとに使える。"""

    async def open(self) -> None:
        """ボットとしてログインする。"""

    async def close(self) -> None:
        """接続を閉じる。"""

    async def send(self, target: SendTarget, text: str) -> str:
        """送り先へ投稿し、投稿の番号を返す。送れなければ ChatError。"""

    async def receive(self, listener: ChatListener) -> None:
        """閉じるまで投稿を受け取り続ける。つなぎ直せない切れ方をしたら ChatError。"""

    async def reply(self, post: IncomingPost, text: str) -> None:
        """投稿へ返信する。できなければ ChatError。"""

    async def mark_undelivered(self, post: IncomingPost) -> None:
        """投稿に、ARGOS へ届かなかった印を付ける。できなければ ChatError。"""

    def typing(self, post: IncomingPost) -> AbstractAsyncContextManager[None]:
        """投稿のあったチャンネルに「入力中」を出しておく。出せなくても失敗にしない。"""

    async def latest_post_id(self, channel_id: str) -> str:
        """チャンネルの最後の投稿の番号を返す。投稿がなければ "0"。取れなければ ChatError。"""

    async def posts_after(self, channel_id: str, post_id: str) -> list[IncomingPost]:
        """ある投稿より後の投稿を、古い順に返す。多すぎれば新しいものだけ。取れなければ ChatError。"""
