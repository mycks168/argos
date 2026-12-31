"""画面に並べるエージェントのスロットと、それぞれの状態（今のスロット・処理中・未読・モデル）。

`DashboardState` のロックの中だけで使う。自分ではロックを持たない。
"""

from __future__ import annotations

from copy import deepcopy

from argos.config.agent_slot import runtime_slot_key
from argos.services.dashboard.dashboard_models import SlotInfo
from argos.services.dashboard.dashboard_time import now_iso


class SlotRoster:
    """登録した順に並ぶスロットの表示情報。"""

    def __init__(self) -> None:
        """スロットのない状態から始める。"""
        self._slots: dict[str, SlotInfo] = {}
        self._order: list[str] = []
        self._private_keys: set[str] = set()

    def items(self) -> list[SlotInfo]:
        """画面に出すスロットの写しを、登録した順に返す。"""
        return deepcopy([self._slots[key] for key in self._order if key not in self._private_keys])

    def hide(self, key: str) -> None:
        """登録済みのスロットを、画面に出さない非公開のものにする。"""
        self._private_keys.add(key)

    def is_private(self, key: str) -> bool:
        """画面に出さないスロットかを返す。"""
        return key in self._private_keys

    def contains(self, key: str) -> bool:
        """そのキーのスロットが登録されているかを返す。"""
        return key in self._slots

    def has_unread(self, name: str) -> bool:
        """指定した名前のスロットに、未読の返事があるかを返す。"""
        return any(slot["name"] == name and slot["unread"] for slot in self._slots.values())

    def is_busy(self, key: str) -> bool:
        """そのキーのスロットが処理中かを返す。"""
        return key in self._slots and self._slots[key]["busy"]

    def ensure(self, name: str, provider: str, *, current_key: str) -> str:
        """スロットがなければ登録し、そのキーを返す。今のスロットなら、選ばれている印を付ける。"""
        key = runtime_slot_key(name, provider)
        if key not in self._slots:
            self._slots[key] = {
                "key": key,
                "name": name,
                "provider": provider,
                "model": "",
                "active": key == current_key,
                "busy": False,
                "unread": False,
                "updated_at": now_iso(),
            }
            self._order.append(key)
        return key

    def activate(self, key: str) -> None:
        """そのスロットだけを選ばれている状態にし、未読を消す。"""
        for slot in self._slots.values():
            slot["active"] = False
        self._slots[key] = {**self._slots[key], "active": True, "unread": False, "updated_at": now_iso()}

    def set_model(self, key: str, model: str) -> None:
        """スロットのモデル名を変える。"""
        self._slots[key] = {**self._slots[key], "model": model}

    def set_busy(self, key: str, busy: bool) -> None:
        """スロットの処理中の印を変える。"""
        self._slots[key] = {**self._slots[key], "busy": busy, "updated_at": now_iso()}

    def set_unread(self, key: str, unread: bool) -> None:
        """スロットの未読の印を変える。"""
        self._slots[key] = {**self._slots[key], "unread": unread, "updated_at": now_iso()}
