"""今のスロットの設定を、名前と種類から引く関数。"""

from __future__ import annotations

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings, resolve_agent_slot_model


def find_slot(settings: Settings, name: str, provider: str) -> AgentSlot | None:
    """名前と種類が一致する会話スロットの設定を返す。無ければ None。"""
    return next((slot for slot in settings.agent.slots if slot.name == name and slot.provider == provider), None)


def public_slots(settings: Settings) -> list[AgentSlot]:
    """画面と声に出してよいスロットを、設定の順に返す。"""
    return [slot for slot in settings.agent.slots if not slot.is_private]


def slot_model(settings: Settings, name: str, provider: str) -> str:
    """スロットで表示・実行するモデル名を返す。スロットが無ければ空文字。"""
    slot = find_slot(settings, name, provider)
    return resolve_agent_slot_model(settings, slot) if slot is not None else ""


def usage_provider(settings: Settings, name: str, provider: str) -> str:
    """スロットの利用枠を取るときのプロバイダ名を返す。リモートスロットは接続先のプロバイダを使う。"""
    slot = find_slot(settings, name, provider)
    if slot is None:
        return provider.strip().lower()
    if slot.slot_type == "remote" and slot.remote_provider.strip():
        return slot.remote_provider.strip().lower()
    return slot.provider.strip().lower()


def previous_cycle_slot(settings: Settings, name: str, provider: str) -> AgentSlot | None:
    """PTT巡回対象のうち、指定スロットの前の会話スロットを返す。スロットがなければNone。"""
    candidates = [slot for slot in public_slots(settings) if slot.ptt_cycle] or public_slots(settings)
    if not candidates:
        return None
    current_index = next(
        (index for index, slot in enumerate(candidates) if (slot.name, slot.provider) == (name, provider)), 0
    )
    return candidates[(current_index - 1) % len(candidates)]
