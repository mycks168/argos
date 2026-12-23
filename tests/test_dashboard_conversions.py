"""ダッシュボードの表示状態へ直す変換と、画面へ送る形のテスト。"""

from __future__ import annotations

from argos.services.dashboard.dashboard_conversions import (
    message_from_history,
    message_identity,
    overlay_state_from_stacks,
    wifi_from_status,
)
from argos.services.dashboard.dashboard_models import (
    NotificationSpeech,
    OverlayContent,
    OverlayItem,
)
from argos.services.dashboard.state import DashboardState

BASE_LAYER: OverlayItem = {"type": "conversation", "title": "会話", "created_at": "t0"}


def test_message_from_history_keeps_known_roles_and_fills_missing_fields():
    """役割が会話のものだけを残し、IDと時刻がなければ代わりの値を入れる。"""
    message = message_from_history({"role": " user ", "text": "こんにちは"}, "new-id", "now")
    assert message == {"id": "new-id", "role": "user", "text": "こんにちは", "streaming": False, "created_at": "now"}
    kept = message_from_history({"id": "a", "role": "assistant", "text": "はい", "created_at": "t1"}, "x", "y")
    assert kept is not None and kept["id"] == "a" and kept["created_at"] == "t1"


def test_message_from_history_drops_other_roles_and_empty_text():
    """システムなど他の役割や、本文が空の履歴は捨てる。"""
    assert message_from_history({"role": "system", "text": "設定"}, "x", "y") is None
    assert message_from_history({"role": "user", "text": ""}, "x", "y") is None


def test_message_identity_uses_id_role_text_and_time():
    """同じ会話かは、ID・役割・本文・時刻の組で見分ける。足りない項目は空にする。"""
    assert message_identity({"id": "a", "role": "user", "text": "t", "created_at": "c"}) == ("a", "user", "t", "c")
    assert message_identity({}) == ("", "", "", "")


def test_wifi_from_status_treats_non_integer_strength_as_unknown():
    """強さが整数でなければ（真偽値・文字列も含めて）不明にする。"""
    wifi = wifi_from_status({"connected": True, "interface": "wlan0", "ssid": "home", "quality": 70, "level_dbm": -50}, "now")
    assert wifi == {"connected": True, "interface": "wlan0", "ssid": "home", "quality": 70, "level_dbm": -50, "updated_at": "now"}
    unknown = wifi_from_status({"quality": True, "level_dbm": "-50"}, "now")
    assert unknown["quality"] is None and unknown["level_dbm"] is None and unknown["connected"] is False


def test_overlay_state_prefers_right_and_ignores_base_layers():
    """右に重ねていれば右を、なければ左を返す。既定の表示だけなら重ねていない。"""
    top: OverlayItem = {"type": "map", "title": "地図", "created_at": "t1", "options": {"zoom": 13}}
    left: OverlayItem = {"type": "html", "title": "左", "created_at": "t2"}
    assert overlay_state_from_stacks([BASE_LAYER], [BASE_LAYER], "now") == {"active": False, "updated_at": "now"}
    right_state = overlay_state_from_stacks([BASE_LAYER, left], [BASE_LAYER, top], "now")
    assert right_state == {"active": True, "type": "map", "title": "地図", "content": "", "url": "", "options": {"zoom": 13}, "updated_at": "now"}
    left_state = overlay_state_from_stacks([BASE_LAYER, left], [BASE_LAYER], "now")
    assert left_state["title"] == "左" and left_state.get("options") == {}


def test_snapshot_keeps_the_json_shape_sent_to_screens():
    """画面へ送る状態のキーの並びと中身の形を変えない。"""
    state = DashboardState()
    state.set_agent("作業", "codex", "gpt", "")
    state.add_message("user", "質問")
    state.add_notification("題名", "本文", speech=NotificationSpeech(text="読み上げ"))
    state.set_wifi_status({"connected": True, "interface": "wlan0", "ssid": "home", "quality": 70, "level_dbm": -50})
    state.push_overlay("right", OverlayContent("map", "地図", options={"zoom": 13}))

    snapshot = state.snapshot()

    assert list(snapshot) == [
        "revision", "status", "agent", "slots", "agent_usage", "audio", "microphone", "network",
        "bluetooth_devices", "center_alert", "overlay", "display_activity", "capabilities",
        "messages", "notifications", "slot_stacks",
    ]
    assert set(snapshot["agent"]) == {"name", "provider", "model", "usage_provider", "updated_at"}
    assert set(snapshot["slots"][0]) == {"key", "name", "provider", "model", "active", "busy", "unread", "updated_at"}
    assert set(snapshot["messages"][0]) == {"id", "role", "text", "streaming", "created_at"}
    assert set(snapshot["notifications"][0]) == {
        "id", "title", "text", "source", "priority", "image_url", "link_url", "display",
        "duration_seconds", "created_at", "speech_text",
    }
    assert set(snapshot["network"]["wifi"]) == {"connected", "interface", "ssid", "quality", "level_dbm", "updated_at"}
    assert set(snapshot["overlay"]) == {"active", "type", "title", "content", "url", "options", "updated_at"}
    assert set(snapshot["slot_stacks"]["right"][0]) == {"type", "title", "created_at"}
    assert set(snapshot["slot_stacks"]["right"][1]) == {"type", "title", "content", "url", "options", "created_at"}
