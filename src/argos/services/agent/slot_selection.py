"""会話スロットの一覧から、次に使うスロットや名前で選ぶスロットの位置を決める純粋な関数。"""

from __future__ import annotations

from collections.abc import Sequence

from argos.config.agent_slot import AgentSlot


def next_cycle_index(slots: Sequence[AgentSlot], current_index: int) -> int:
    """PTT で巡回するスロットのうち、今より後ろで最初のものの位置を返す。末尾なら先頭へ戻る。

    巡回の対象（ptt_cycle）が1つもなければ、すべてのスロットを巡回する。
    """
    candidates = [index for index, slot in enumerate(slots) if slot.ptt_cycle] or list(range(len(slots)))
    return next((index for index in candidates if index > current_index), candidates[0])


def find_slot_index(slots: Sequence[AgentSlot], name: str, provider: str) -> int | None:
    """名前と provider が一致するスロットの位置を返す。なければ None を返す。"""
    return next(
        (index for index, slot in enumerate(slots) if slot.name == name and slot.provider == provider),
        None,
    )
