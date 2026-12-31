"""チャットの接続部品に求める形と、接続部品が返す失敗の種類。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class SendTarget:
    """送り先。channel はチャンネル、user は個人へのダイレクトメッセージ。chat_id はチャット側の番号。"""

    kind: Literal["channel", "user"]
    chat_id: str


class ChatError(Exception):
    """チャットへ送れなかった。message は利用者への説明に使う。"""


class ChatRejectedError(ChatError):
    """チャットが受け付けなかった（権限がない、送り先がないなど）。届いていない。"""


class ChatDisconnectedError(ChatError):
    """チャットにつながらなかった。届いていない。"""


class ChatTimeoutError(ChatError):
    """時間内に終わらなかった。届いたか分からない。"""


class ChatConnector(Protocol):
    """1つのボットとして、チャットに投稿する接続部品。"""

    async def open(self) -> None:
        """ボットとしてログインする。"""

    async def close(self) -> None:
        """接続を閉じる。"""

    async def send(self, target: SendTarget, text: str) -> str:
        """送り先へ投稿し、投稿の番号を返す。送れなければ ChatError。"""
