"""LLMエージェントの共通クライアント。"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from argos.config.agent_slot import AgentSlot
from argos.config.agent_slot_options import is_tmux_provider
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.services.agent.conversation_store import ConversationStore
from argos.services.agent.prompt_state import SystemPromptStateStore
from argos.services.agent.providers.antigravity import AntigravityCliClient
from argos.services.agent.providers.claude.cli import ClaudeCliClient
from argos.services.agent.providers.codex.cli import CodexCliClient
from argos.services.agent.providers.hermes import HermesCliClient
from argos.services.agent.slot_selection import find_slot_index, next_cycle_index
from argos.services.agent.system_prompt import build_agent_prompt


class ProviderClient(Protocol):
    """1つの会話スロットを受け持つ provider のクライアント（Codex・Claude・Antigravity など）。"""

    @property
    def current_name(self) -> str:
        """会話スロット名を返す。"""

    @property
    def current_provider(self) -> str:
        """会話スロットのprovider名を返す。"""

    @property
    def current_model(self) -> str:
        """会話スロットで指定するモデルを返す。"""

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""

    def reset_current(self) -> None:
        """スロットを新規会話として扱う。"""

    def ask(self, prompt: str) -> str:
        """プロンプトを送り、最終応答を返す。"""

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """プロンプトを送り、応答差分を順に返す。"""


class AgentClient(Protocol):
    """ARGOS本体から見たLLMエージェントの共通インターフェース。"""

    @property
    def current_name(self) -> str:
        """現在の会話スロット名を返す。"""

    @property
    def current_provider(self) -> str:
        """現在の会話スロットのprovider名を返す。"""

    @property
    def current_model(self) -> str:
        """現在の会話スロットで指定するモデルを返す。"""

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""

    def select_slot(self, name: str, provider: str) -> str:
        """名前とproviderが一致する会話スロットへ切り替え、名前を返す。"""

    def reset_current(self) -> None:
        """現在のスロットを新規会話として扱う。"""

    def ask(self, prompt: str) -> str:
        """現在の会話スロットへプロンプトを送り、最終応答を返す。"""

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """現在の会話スロットへプロンプトを送り、応答差分を順に返す。"""

    def ask_slot_stream(self, name: str, provider: str, prompt: str) -> Iterable[str]:
        """指定した会話スロットへプロンプトを送り、応答差分を順に返す。"""


@dataclass
class AgentRoute:
    """1つのスロットと対応するproviderクライアント。"""

    slot: AgentSlot
    client: ProviderClient


class SystemPromptAgentClient:
    """各エージェントの会話開始時だけARGOS共通の指示を付与する。"""

    def __init__(self, client: AgentClient, settings: Settings) -> None:
        """実エージェントクライアントと設定を保持する。"""
        self._client = client
        self._settings = settings
        self._slots = settings.agent.slots
        self._index = 0
        self._store = SystemPromptStateStore(Path(settings.agent.system_prompt_state_path).expanduser())
        self._memory_store = ConversationStore(
            Path(settings.conversation_memory.path).expanduser(),
            settings.conversation_memory.enabled,
        )

    def __getattr__(self, name: str) -> object:
        """共通インターフェース外の機能は実クライアントへ委譲する。"""
        return getattr(self._client, name)

    @property
    def current_name(self) -> str:
        """現在の会話スロット名を返す。"""
        return self._client.current_name

    @property
    def current_provider(self) -> str:
        """現在の会話スロットのprovider名を返す。"""
        return self._client.current_provider

    @property
    def current_model(self) -> str:
        """現在の会話スロットで指定するモデルを返す。"""
        return self._client.current_model

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""
        name = self._client.next_slot()
        self._follow_slot(self.current_name, self.current_provider)
        return name

    def select_slot(self, name: str, provider: str) -> str:
        """名前とproviderが一致する会話スロットへ切り替える。"""
        selected = self._client.select_slot(name, provider)
        self._follow_slot(name, provider)
        return selected

    def _follow_slot(self, name: str, provider: str) -> None:
        """切り替え先のスロットが一覧にあれば、その位置を覚える。"""
        index = find_slot_index(self._slots, name, provider)
        if index is not None:
            self._index = index

    def reset_current(self) -> None:
        """現在のスロットを新規会話として扱う。"""
        self._client.reset_current()
        self._store.clear(self._current_key())

    def ask(self, prompt: str) -> str:
        """必要な場合だけ共通指示を付与して最終応答を返す。"""
        prompt_to_send, system_injected, memory_injected = self._prepare_prompt(prompt)
        response = self._client.ask(prompt_to_send)
        if system_injected:
            self._store.mark_injected(self._current_key())
        if memory_injected:
            self._memory_store.clear_memory(self._current_key())
        return response

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """必要な場合だけ共通指示を付与して応答差分を順に返す。"""
        yield from self._ask_slot_stream(self._index, prompt, is_explicit=False)

    def ask_slot_stream(self, name: str, provider: str, prompt: str) -> Iterable[str]:
        """選択中スロットを変えず、指定スロットへ応答を依頼する。"""
        index = self._find_slot_index(name, provider)
        yield from self._ask_slot_stream(index, prompt, is_explicit=True)

    def _ask_slot_stream(
        self,
        index: int,
        prompt: str,
        *,
        is_explicit: bool,
    ) -> Iterable[str]:
        """指定インデックスの共通指示と引き継ぎ状態を安全に反映する。"""
        slot = self._slots[index]
        key = self._slot_key(index)
        prompt_to_send, system_injected, memory_injected = self._prepare_prompt_for_slot(
            slot,
            key,
            prompt,
        )
        completed = False
        try:
            stream = (
                self._client.ask_slot_stream(slot.name, slot.provider, prompt_to_send)
                if is_explicit
                else self._client.ask_stream(prompt_to_send)
            )
            yield from stream
            completed = True
        finally:
            if system_injected and completed:
                self._store.mark_injected(key)
            if memory_injected and completed:
                self._memory_store.clear_memory(key)

    def save_resume_memory(self, summary: str) -> None:
        """現在スロットの次回セッションへ渡す要約を保存する。"""
        self._memory_store.save_memory(self._current_key(), summary)

    def _prepare_prompt(self, prompt: str) -> tuple[str, bool, bool]:
        """未注入の共通指示と引き継ぎ要約をプロンプトへ付与する。"""
        key = self._current_key()
        slot = self._slots[self._index]
        return self._prepare_prompt_for_slot(slot, key, prompt)

    def _prepare_prompt_for_slot(
        self,
        slot: AgentSlot,
        key: str,
        prompt: str,
    ) -> tuple[str, bool, bool]:
        """指定スロットの未注入指示と引き継ぎ要約を付与する。"""
        system_injected = False
        prompt_to_send = prompt
        if slot.provider != "remote" and not self._store.is_injected(key):
            prompt_to_send = build_agent_prompt(prompt_to_send, self._settings)
            system_injected = prompt_to_send != prompt
        memory = self._memory_store.load_memory(key)
        if memory:
            prompt_to_send = (
                "以下は以前のセッションから引き継いだ要約です。事実として参照し、"
                "現在の依頼を優先してください。\n\n"
                f"{memory}\n\n現在の依頼:\n{prompt_to_send}"
            )
        return prompt_to_send, system_injected, bool(memory)

    def _find_slot_index(self, name: str, provider: str) -> int:
        """名前とproviderが一致するスロットのインデックスを返す。"""
        for index, slot in enumerate(self._slots):
            if slot.name == name and slot.provider == provider:
                return index
        raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")

    def _current_key(self) -> str:
        """現在スロットの注入済み状態キーを返す。"""
        if self._slots:
            return self._slot_key(self._index)
        raw = f"{self.current_name}\0{self.current_provider}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _slot_key(self, index: int) -> str:
        """スロット固有の状態保存キーを返す。"""
        slot = self._slots[index]
        raw = f"{slot.name}\0{slot.provider}\0{slot.cwd}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class RoutedAgentClient:
    """スロットごとにproviderクライアントへ振り分ける。"""

    def __init__(self, settings: Settings) -> None:
        """設定から各スロットのproviderクライアントを作成する。"""
        self._settings = settings
        self._routes = [AgentRoute(slot=slot, client=create_provider_client(settings, slot)) for slot in settings.agent.slots]
        if not self._routes:
            raise ValueError("エージェントスロットが設定されていません")
        self._index = 0

    @property
    def current_name(self) -> str:
        """現在の会話スロット名を返す。"""
        return self._routes[self._index].slot.name

    @property
    def current_provider(self) -> str:
        """現在の会話スロットのprovider名を返す。"""
        return self._routes[self._index].slot.provider

    @property
    def current_model(self) -> str:
        """現在の会話スロットで指定するモデルを返す。"""
        return resolve_agent_slot_model(self._settings, self._routes[self._index].slot)

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""
        self._index = next_cycle_index([route.slot for route in self._routes], self._index)
        return self.current_name

    def select_slot(self, name: str, provider: str) -> str:
        """名前とproviderが一致する会話スロットへ切り替える。"""
        index = find_slot_index([route.slot for route in self._routes], name, provider)
        if index is None:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        self._index = index
        return self.current_name

    def reset_current(self) -> None:
        """現在のスロットを新規会話として扱う。"""
        self._routes[self._index].client.reset_current()

    def ask(self, prompt: str) -> str:
        """現在の会話スロットへプロンプトを送り、最終応答を返す。"""
        return self._routes[self._index].client.ask(prompt)

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """現在の会話スロットへプロンプトを送り、応答差分を順に返す。"""
        return self._routes[self._index].client.ask_stream(prompt)

    def ask_slot_stream(self, name: str, provider: str, prompt: str) -> Iterable[str]:
        """選択中スロットを変えず、指定スロットへ応答を依頼する。"""
        for route in self._routes:
            if route.slot.name == name and route.slot.provider == provider:
                return route.client.ask_stream(prompt)
        raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")

    def load_current_history(self) -> list[dict[str, object]]:
        """現在スロットが対応していれば外部会話履歴を返す。"""
        loader = getattr(self._routes[self._index].client, "load_current_history", None)
        return loader() if callable(loader) else []


def create_agent_client(settings: Settings) -> AgentClient:
    """設定に応じてLLMエージェントクライアントを作成する。"""
    if settings.agent_runner.url.strip():
        from argos.services.agent.runner.client import RunnerAgentClient

        return SystemPromptAgentClient(RunnerAgentClient(settings), settings)
    return SystemPromptAgentClient(RoutedAgentClient(settings), settings)


def create_provider_client(settings: Settings, slot: AgentSlot) -> ProviderClient:
    """1スロット分のproviderクライアントを作成する。"""
    provider = slot.provider.strip().lower()
    slot_settings = replace(settings, agent_provider=provider, agent_slots=(slot,))
    client: ProviderClient
    if slot.execution_mode == "tmux":
        from argos.services.agent.tmux.claude_client import ClaudeTmuxClient

        if not is_tmux_provider(provider) or slot.slot_type != "local":
            raise ValueError("tmux試験はローカルのClaude・Codex・antigravityのみ対応しています")
        client = ClaudeTmuxClient(settings, slot)
    elif slot.execution_mode == "stream":
        from argos.services.agent.providers.antigravity.stream import (
            AntigravityStreamClient,
        )

        if provider != "antigravity" or slot.slot_type != "local":
            raise ValueError("stream方式はローカルのantigravityのみ対応しています")
        client = AntigravityStreamClient(slot_settings, slot)
    elif provider == "codex":
        client = CodexCliClient(slot_settings)
    elif provider == "antigravity":
        client = AntigravityCliClient(slot_settings)
    elif provider == "hermes":
        client = HermesCliClient(slot_settings)
    elif provider in {"claude", "claudecode"}:
        client = ClaudeCliClient(slot_settings)
    elif provider == "remote":
        from argos.services.agent.remote_argos import RemoteArgosClient

        client = RemoteArgosClient(settings, slot)
    else:
        raise ValueError(f"未対応のエージェントプロバイダーです: {slot.provider}")
    return client


