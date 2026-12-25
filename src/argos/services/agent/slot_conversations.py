"""会話スロットを順に切り替える、CLI 型エージェントのクライアントに共通の部分。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Generator
from typing import Generic, Protocol, TypeVar

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings, resolve_agent_slot_model


class SlotConversation(Protocol):
    """スロット1つ分の会話状態。どの CLI も、少なくともスロットの設定を持つ。"""

    @property
    def slot(self) -> AgentSlot:
        """この会話のスロット設定。"""


ConversationT = TypeVar("ConversationT", bound=SlotConversation)


class SlotConversationClient(ABC, Generic[ConversationT]):
    """会話スロットの一覧と、いま使っているスロットを持つクライアントの土台。"""

    def __init__(self, settings: Settings, conversations: list[ConversationT]) -> None:
        """設定と、スロットごとの会話状態を保持する。最初のスロットから使う。"""
        self._settings = settings
        self._conversations = conversations
        self._index = 0

    @property
    def _current(self) -> ConversationT:
        """いま使っているスロットの会話状態。"""
        return self._conversations[self._index]

    @property
    def current_name(self) -> str:
        """現在の会話スロット名を返す。"""
        return self._current.slot.name

    @property
    def current_provider(self) -> str:
        """現在の会話スロットのprovider名を返す。"""
        return self._current.slot.provider

    @property
    def current_model(self) -> str:
        """現在スロットで指定するモデルを返す。"""
        return resolve_agent_slot_model(self._settings, self._current.slot)

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""
        self._index = (self._index + 1) % len(self._conversations)
        return self.current_name

    def ask(self, prompt: str) -> str:
        """現在の会話スロットへプロンプトを送り、最終応答を返す。"""
        return "".join(self.ask_stream(prompt))

    @abstractmethod
    def ask_stream(self, prompt: str) -> Generator[str, None, None]:
        """現在の会話スロットへプロンプトを送り、応答の差分を順に返す。"""
