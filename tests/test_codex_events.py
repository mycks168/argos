"""Codex のイベントの読み取り（JSONL の1行・セッション ID・返事の差分）のテスト。"""

from __future__ import annotations

from argos.services.agent.providers.codex.events import (
    extract_session_id,
    extract_text_delta,
    load_event,
)


def test_load_event_ignores_broken_and_non_table_lines() -> None:
    """壊れた行や表でない行は、空のイベントとして扱う。"""
    assert load_event("{broken") == {}
    assert load_event("[1, 2]") == {}
    assert load_event('{"type": "x"}') == {"type": "x"}


def test_session_id_from_saved_session_meta() -> None:
    """保存ファイル形式の session_meta からも ID を取り出す。形が違えば空にする。"""
    assert extract_session_id({"type": "session_meta", "payload": {"id": "abc"}}) == "abc"
    assert extract_session_id({"type": "session_meta", "payload": "broken"}) == ""
    assert extract_session_id({"type": "other"}) == ""


def test_text_delta_skips_already_emitted_text() -> None:
    """出し終えた文字の続きだけを返し、出し終えた部分の繰り返しや中身のないイベントは空にする。"""
    message = {"type": "item.completed", "item": {"type": "agent_message", "text": "こんにちは"}}
    assert extract_text_delta(message, "こん") == "にちは"
    assert extract_text_delta({"type": "item.completed", "item": {"type": "agent_message", "text": "にち"}}, "こんにちは") == ""
    assert extract_text_delta(message, "別の文") == "こんにちは"
    assert extract_text_delta({"type": "unknown"}, "") == ""
