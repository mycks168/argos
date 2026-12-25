"""外から届いた値を、ダッシュボードの表示状態の形へ直す純粋な関数。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy

from argos.services.agent.response_text import strip_citations
from argos.services.dashboard.dashboard_models import (
    Message,
    OverlayItem,
    OverlayState,
    WifiInfo,
)

HISTORY_ROLES = frozenset({"user", "assistant"})


def message_from_history(item: Mapping[str, object], fallback_id: str, fallback_created_at: str) -> Message | None:
    """保存済みや外部の履歴の1件を会話の形にする。役割が違うか本文が空なら None を返す。

    外部の履歴には出典の記号が混ざるため、表示の前に取り除く。
    """
    role = str(item.get("role", "")).strip()
    text, _ = strip_citations(str(item.get("text", "")))
    if role not in HISTORY_ROLES or not text:
        return None
    return {
        "id": str(item.get("id", "")).strip() or fallback_id,
        "role": role,
        "text": text,
        "streaming": False,
        "created_at": str(item.get("created_at", "")).strip() or fallback_created_at,
    }


def message_identity(item: Mapping[str, object]) -> tuple[str, str, str, str]:
    """同じ会話かを見分けるための組（ID・役割・本文・時刻）を返す。"""
    return (
        str(item.get("id", "")),
        str(item.get("role", "")),
        str(item.get("text", "")),
        str(item.get("created_at", "")),
    )


def wifi_from_status(status: Mapping[str, object], updated_at: str) -> WifiInfo:
    """Wi-Fi の読み取り結果を表示の形にする。数値でない強さは「不明」にする。"""
    return {
        "connected": bool(status.get("connected", False)),
        "interface": str(status.get("interface", "")),
        "ssid": str(status.get("ssid", "")),
        "quality": _optional_int(status.get("quality")),
        "level_dbm": _optional_int(status.get("level_dbm")),
        "updated_at": updated_at,
    }


def overlay_state_from_stacks(
    center: Sequence[OverlayItem], right: Sequence[OverlayItem], updated_at: str
) -> OverlayState:
    """左右の重なりから、いちばん上に重ねている表示を返す。右を優先する。

    各枠の一番下は既定の表示（会話・通知）なので、2枚以上あるときだけ重ねているとみなす。
    """
    if len(right) > 1:
        top = right[-1]
    elif len(center) > 1:
        top = center[-1]
    else:
        return {"active": False, "updated_at": updated_at}
    return {
        "active": True,
        "type": top["type"],
        "title": top["title"],
        "content": top.get("content", ""),
        "url": top.get("url", ""),
        "options": deepcopy(top.get("options", {})),
        "updated_at": updated_at,
    }


def _optional_int(value: object) -> int | None:
    """整数ならそのまま、それ以外（None・真偽値・文字列など）は None を返す。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value
