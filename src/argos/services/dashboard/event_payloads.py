"""外部表示イベント（POST /api/events）の中身を確かめ、表示状態へ反映する。"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from argos.services.dashboard.dashboard_models import (
    NotificationLook,
    NotificationSpeech,
    OverlayContent,
)
from argos.services.dashboard.state import DashboardState
from argos.value_types.json_types import JsonObject, JsonValue

# 項目ごとの文字数の上限
TYPE_MAX_LENGTH = 40
TITLE_MAX_LENGTH = 120
SHORT_TEXT_MAX_LENGTH = 20
SOURCE_MAX_LENGTH = 80
NOTIFICATION_TEXT_MAX_LENGTH = 2000
URL_MAX_LENGTH = 2000
MESSAGE_TEXT_MAX_LENGTH = 8000
STATUS_LABEL_MAX_LENGTH = 80
OVERLAY_CONTENT_MAX_LENGTH = 64000
NOTIFICATION_DISPLAYS = frozenset({"toast", "center"})
OVERLAY_TARGETS = frozenset({"center", "right"})
OVERLAY_CLEAR_TARGETS = frozenset({"center", "right", "all"})

Payload = Mapping[str, JsonValue]
EventApplier = Callable[[DashboardState, Payload], JsonObject]


def apply_event(state: DashboardState, payload: Payload) -> JsonObject:
    """外部表示イベントを状態へ反映し、応答の JSON を返す。"""
    event_type = required_text(payload, "type", TYPE_MAX_LENGTH)
    applier = EVENT_APPLIERS.get(event_type)
    if applier is not None:
        return applier(state, payload)
    if event_type not in STATE_ACTIONS:
        raise ValueError(f"未対応のイベント種別です: {event_type}")
    action, status = STATE_ACTIONS[event_type]
    action(state)
    return {"status": status}


def _apply_notification(state: DashboardState, payload: Payload) -> JsonObject:
    """通知を足す。target（宛先ラベル）は将来の一斉通知向けで、受け取って無視する。"""
    display = optional_text(payload, "display", SHORT_TEXT_MAX_LENGTH) or "toast"
    if display not in NOTIFICATION_DISPLAYS:
        raise ValueError(f"無効な display です: {display}")
    notification_id = state.add_notification(
        title=required_text(payload, "title", TITLE_MAX_LENGTH),
        text=optional_text(payload, "text", NOTIFICATION_TEXT_MAX_LENGTH),
        source=optional_text(payload, "source", SOURCE_MAX_LENGTH),
        look=NotificationLook(
            priority=optional_text(payload, "priority", SHORT_TEXT_MAX_LENGTH) or "normal",
            image_url=optional_text(payload, "image_url", URL_MAX_LENGTH),
            link_url=optional_text(payload, "link_url", URL_MAX_LENGTH),
            display=display,
            duration_seconds=optional_number(payload, "duration_seconds"),
        ),
        # speak を指定した通知は、外部通知の処理が読み上げを決める（通知の読み上げとの二重読みを防ぐ）。
        speech=NotificationSpeech(sender_speaks="speak" in payload),
    )
    return {"id": notification_id}


def _apply_message(role: str) -> EventApplier:
    """会話の発言を足す関数を、話し手ごとに作る。"""

    def apply(state: DashboardState, payload: Payload) -> JsonObject:
        """発言を会話の履歴へ足す。"""
        return {"id": state.add_message(role, required_text(payload, "text", MESSAGE_TEXT_MAX_LENGTH))}

    return apply


def _apply_status(state: DashboardState, payload: Payload) -> JsonObject:
    """状態の表示を変える。"""
    state.set_status(required_text(payload, "code", TYPE_MAX_LENGTH), required_text(payload, "label", STATUS_LABEL_MAX_LENGTH))
    return {"status": "updated"}


def _apply_overlay(state: DashboardState, payload: Payload) -> JsonObject:
    """中央か右に重ね表示を出す。"""
    target_slot = optional_text(payload, "target_slot", SHORT_TEXT_MAX_LENGTH) or "right"
    if target_slot not in OVERLAY_TARGETS:
        raise ValueError(f"無効な target_slot です: {target_slot}")
    options = payload.get("options")
    state.push_overlay(
        target_slot,
        OverlayContent(
            type=required_text(payload, "overlay_type", TYPE_MAX_LENGTH),
            title=required_text(payload, "title", TITLE_MAX_LENGTH),
            content=optional_text(payload, "content", OVERLAY_CONTENT_MAX_LENGTH),
            url=optional_text(payload, "url", URL_MAX_LENGTH),
            options=_json_object_or_none(options),
        ),
        replace_top=bool(payload.get("replace_top", False)),
    )
    return {"status": "overlay_updated"}


def _apply_clear_overlay(state: DashboardState, payload: Payload) -> JsonObject:
    """重ね表示を消す。all_layers が真なら、重なった表示をすべて消す（「全部消して」）。"""
    target_slot = optional_text(payload, "target_slot", SHORT_TEXT_MAX_LENGTH) or "all"
    if target_slot not in OVERLAY_CLEAR_TARGETS:
        raise ValueError(f"無効な target_slot です: {target_slot}")
    state.pop_overlay(target_slot, all_layers=payload.get("all_layers") is True)
    return {"status": "overlay_cleared"}


EVENT_APPLIERS: dict[str, EventApplier] = {
    "notification": _apply_notification,
    "user_message": _apply_message("user"),
    "agent_message": _apply_message("assistant"),
    "status": _apply_status,
    "overlay": _apply_overlay,
    "clear_overlay": _apply_clear_overlay,
}
# 中身を使わず状態を変えるだけのイベントと、返す status
STATE_ACTIONS: dict[str, tuple[Callable[[DashboardState], None], str]] = {
    "clear_center_alert": (DashboardState.clear_center_alert, "cleared"),
    "clear_notifications": (DashboardState.clear_notifications, "cleared"),
    "swap_slots": (DashboardState.swap_slots, "slots_swapped"),
}


def _json_object_or_none(value: JsonValue | None) -> JsonObject | None:
    """重ね表示の options を、JSON のオブジェクトなら返し、それ以外なら None にする。"""
    return value if isinstance(value, dict) else None


def required_text(payload: Payload, key: str, max_length: int) -> str:
    """必須文字列を検証して返す。"""
    value = optional_text(payload, key, max_length)
    if not value:
        raise ValueError(f"{key} は必須です")
    return value


def optional_text(payload: Payload, key: str, max_length: int) -> str:
    """任意文字列を検証して返す。"""
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key} は文字列で指定してください")
    if len(value) > max_length:
        raise ValueError(f"{key} が長すぎます")
    return value


def optional_number(payload: Payload, key: str, default: float = 0.0) -> float:
    """任意の非負数を検証して返す。"""
    if key not in payload:
        return default
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} は数値で指定してください")
    if value < 0:
        raise ValueError(f"{key} は0以上で指定してください")
    return float(value)
