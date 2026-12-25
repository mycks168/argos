"""PTT ボタンを短押し・ダブルクリックとみなす時間の上限（設定の値）。"""

from __future__ import annotations

from dataclasses import dataclass

# 反応の良い有線ボタンで、普通の速さの2回押しを取りこぼさない値。
DEFAULT_DOUBLE_CLICK_MAX_PRESS_SECONDS = 0.35


DEFAULT_DOUBLE_CLICK_MAX_GAP_SECONDS = 0.50


@dataclass(frozen=True)
class DoubleClickTiming:
    """短押し・ダブルクリックとみなす時間の上限（秒）。

    間隔を長くするほど、1回押しの確定（録音の破棄や本人確認録音の受け渡し）もその分遅れる。
    """

    max_press_seconds: float = DEFAULT_DOUBLE_CLICK_MAX_PRESS_SECONDS
    max_gap_seconds: float = DEFAULT_DOUBLE_CLICK_MAX_GAP_SECONDS

    def __post_init__(self) -> None:
        """0以下の時間では判定が成り立たないため、設定の誤りとしてはじく。"""
        for name in ("max_press_seconds", "max_gap_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"PTTのダブルクリック判定の {name} は0より大きい秒数にしてください: {getattr(self, name)}")
