"""画面の中央と右に重ねて出す一時的な表示（地図・画像・Markdown など）の積み重ね。

`DashboardState` のロックの中だけで使う。自分ではロックを持たない。
"""

from __future__ import annotations

from copy import deepcopy

from argos.services.dashboard.dashboard_conversions import overlay_state_from_stacks
from argos.services.dashboard.dashboard_models import (
    OverlayContent,
    OverlayItem,
    OverlayState,
    SlotStacks,
)
from argos.services.dashboard.dashboard_time import now_iso


class OverlayStacks:
    """中央と右の表示の積み重ねと、いちばん上の表示の要約（`overlay`）。一番下には既定の表示を置く。"""

    def __init__(self) -> None:
        """中央は会話、右は通知を既定の表示にする。"""
        self._center: list[OverlayItem] = [{"type": "conversation", "title": "会話", "created_at": now_iso()}]
        self._right: list[OverlayItem] = [{"type": "notifications", "title": "通知", "created_at": now_iso()}]
        self.state: OverlayState = {"active": False, "updated_at": now_iso()}

    def stacks(self) -> SlotStacks:
        """中央と右の積み重ねの写しを返す。"""
        return {"center": deepcopy(self._center), "right": deepcopy(self._right)}

    def push(self, target_slot: str, overlay: OverlayContent, *, replace_top: bool) -> None:
        """指定した側に表示を重ねる。replace_top なら、既定の表示より上にある一番上を差し替える。"""
        stack = self._center if target_slot == "center" else self._right
        options = deepcopy(overlay.options) if overlay.options is not None else {}
        item: OverlayItem = {
            "type": overlay.type,
            "title": overlay.title,
            "content": overlay.content,
            "url": overlay.url,
            "options": options,
            "created_at": now_iso(),
        }
        if replace_top and len(stack) > 1:
            stack[-1] = item
        else:
            stack.append(item)
        self.state = {
            "active": True,
            "type": overlay.type,
            "title": overlay.title,
            "content": overlay.content,
            "url": overlay.url,
            "options": deepcopy(options),
            "updated_at": now_iso(),
        }

    def pop(self, target_slot: str, *, all_layers: bool) -> None:
        """指定した側（all なら両方）から、重ねた表示を1枚（all_layers なら全部）外す。"""
        targets = ["center", "right"] if target_slot == "all" else [target_slot]
        for target in targets:
            _pop_layers(self._center if target == "center" else self._right, all_layers)
        self._refresh_state()

    def swap(self) -> None:
        """中央と右の積み重ねを、まるごと入れ替える。"""
        self._center, self._right = self._right, self._center
        self._refresh_state()

    def _refresh_state(self) -> None:
        """積み重ねから、いちばん上の表示の要約を作り直す。"""
        self.state = overlay_state_from_stacks(self._center, self._right, now_iso())


def _pop_layers(stack: list[OverlayItem], all_layers: bool) -> None:
    """重ねた表示を1枚（all_layers なら全部）外す。一番下の既定の表示は残す。"""
    while len(stack) > 1:
        stack.pop()
        if not all_layers:
            return
