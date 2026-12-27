"""ダッシュボードの表示状態と、その部品（会話の履歴など）の細かい動きのテスト。"""

from __future__ import annotations

from argos.config.agent_slot import runtime_slot_key
from argos.services.dashboard.conversation_log import ConversationLog
from argos.services.dashboard.state import DashboardState


def test_agent_usage_presence_ignores_case() -> None:
    """利用枠の表示があるかは、取得元の大文字小文字を区別せずに答える。"""
    state = DashboardState()
    assert not state.has_agent_usage("Codex")
    state.set_agent_usage(" Codex ", {"five_hour": 10})
    assert state.has_agent_usage("codex")


def test_message_updates_ignore_empty_delta_and_unknown_ids() -> None:
    """空の追記と、知らない ID への追記・完了は何もしない。"""
    state = DashboardState()
    message_id = state.add_message("assistant", "途中", streaming=True)
    revision = state.snapshot()["revision"]
    state.append_message(message_id, "")
    state.append_message("missing", "続き")
    state.finish_message("missing")
    assert state.snapshot()["revision"] == revision
    assert state.snapshot()["messages"][0]["text"] == "途中"


def test_replace_drops_malformed_history_items() -> None:
    """形の合わない履歴は捨てて、残りで置き換える。"""
    log = ConversationLog(max_messages=10)
    key = runtime_slot_key("作業", "codex")
    log.replace(key, [{"role": "user", "text": "こんにちは"}, {"unexpected": True}])
    assert [message["text"] for message in log.messages(key)] == ["こんにちは"]


def test_dropped_messages_are_forgotten() -> None:
    """上限を超えて消えたメッセージは、ID で探しても見つからない。"""
    log = ConversationLog(max_messages=1)
    key = runtime_slot_key("作業", "codex")
    first = log.add(key, "user", "1", streaming=False)
    second = log.add(key, "user", "2", streaming=False)
    assert log.find(first) is None
    found = log.find(second)
    assert found is not None
    assert found["text"] == "2"


def test_change_feed_skips_subscribers_with_unread_revision() -> None:
    """前の知らせを読んでいない購読者には、新しい版を積まない。外した購読者には送らない。"""
    state = DashboardState()
    waiting = state.subscribe()
    removed = state.subscribe()
    state.unsubscribe(removed)
    state.set_audio_muted(True)
    state.set_audio_muted(False)
    assert waiting.get_nowait() == 1
    assert waiting.empty()
    assert removed.empty()
