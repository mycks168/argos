"""会話スロットの位置を決める関数のテスト。"""

from argos.config.agent_slot import AgentSlot
from argos.services.agent.slot_selection import find_slot_index, next_cycle_index


def _slot(name: str, provider: str = "claude", ptt_cycle: bool = True) -> AgentSlot:
    """テスト用のスロットを作る。"""
    return AgentSlot(name=name, provider=provider, cwd="/tmp", ptt_cycle=ptt_cycle)


def test_next_cycle_index_skips_slots_outside_cycle_and_wraps() -> None:
    """巡回しないスロットは飛ばし、末尾の次は先頭の巡回スロットに戻る。"""
    slots = [_slot("a"), _slot("b", ptt_cycle=False), _slot("c")]
    assert next_cycle_index(slots, 0) == 2
    assert next_cycle_index(slots, 2) == 0


def test_next_cycle_index_uses_all_slots_when_none_cycle() -> None:
    """巡回の対象がなければ、すべてのスロットを順に回る。"""
    slots = [_slot("a", ptt_cycle=False), _slot("b", ptt_cycle=False)]
    assert next_cycle_index(slots, 0) == 1


def test_find_slot_index_matches_name_and_provider() -> None:
    """名前と provider の両方が合うスロットを探す。"""
    slots = [_slot("a"), _slot("a", provider="codex")]
    assert find_slot_index(slots, "a", "codex") == 1
    assert find_slot_index(slots, "z", "claude") is None
