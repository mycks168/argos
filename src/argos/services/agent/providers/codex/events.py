"""codex exec --json が出すイベント（JSONL の1行）から、セッション ID と返事の文字を取り出す純粋な変換。"""

from __future__ import annotations

import json

from argos.value_types.json_types import JsonObject, JsonValue


def load_event(line: str) -> JsonObject:
    """Codex JSONL の1行をイベント辞書として読み込む。"""
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return {}
    return event if isinstance(event, dict) else {}


def extract_session_id(event: JsonObject) -> str:
    """Codex イベントからセッションIDを取り出す。

    現行の `codex exec --json` は起動時に `thread.started` で `thread_id` を返す。
    旧バージョンの `session_meta`（`~/.codex/sessions/` 配下の保存ファイル形式）も
    念のため互換対応する。
    """
    if event.get("type") == "thread.started":
        value = event.get("thread_id", "")
        return value if isinstance(value, str) else ""
    if event.get("type") == "session_meta":
        payload = event.get("payload", {})
        if not isinstance(payload, dict):
            return ""
        value = payload.get("id", "")
        return value if isinstance(value, str) else ""
    return ""


def extract_text_delta(event: JsonObject, emitted: str) -> str:
    """Codex イベントから未出力の応答テキストを取り出す。"""
    text = extract_text(event)
    if not text:
        return ""
    if text.startswith(emitted):
        return text[len(emitted):]
    if text in emitted:
        return ""
    return text


def extract_text(event: JsonObject) -> str:
    """Codex イベントから読み上げ対象のテキストを取り出す。

    現行の `codex exec --json` は `item.completed`（`item.type == "agent_message"`）で
    完成済みのエージェント発話を1件ずつ返す。`command_execution` など他のitem種別は
    読み上げ対象に含めない。旧バージョンの `event_msg`/`response_item` 形式も
    念のため互換対応する。
    """
    kind = event.get("type")
    if kind == "item.completed":
        return _completed_item_text(event.get("item"))
    payload = event.get("payload")
    payload_readers = {"event_msg": _event_message_text, "response_item": _response_item_text}
    reader = payload_readers.get(str(kind))
    if reader is None or not isinstance(payload, dict):
        return ""
    return reader(payload)


def _completed_item_text(item: JsonValue) -> str:
    """item.completed の item がエージェント発話なら、その本文を返す。"""
    if isinstance(item, dict) and item.get("type") == "agent_message":
        return str(item.get("text", ""))
    return ""


def _event_message_text(payload: JsonObject) -> str:
    """event_msg 形式から、最終回答または完了時のメッセージを返す。"""
    if payload.get("type") == "agent_message" and payload.get("phase") in ("final_answer", None):
        return str(payload.get("message", ""))
    if payload.get("type") == "task_complete":
        return str(payload.get("last_agent_message", ""))
    return ""


def _response_item_text(item: JsonObject) -> str:
    """response_item 形式のアシスタント発話から、出力テキストをつなげて返す。"""
    if item.get("type") != "message" or item.get("role") != "assistant":
        return ""
    contents = item.get("content")
    if not isinstance(contents, list):
        return ""
    parts = [
        str(content.get("text", ""))
        for content in contents
        if isinstance(content, dict) and content.get("type") == "output_text"
    ]
    return "".join(parts)
