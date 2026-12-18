"""分野ごとにまとめた設定値。

`Settings` の横並びの項目を、分野ごとの小さなクラスとして取り出すために使う。
段階的な整理の途中なので、値の元は今も `Settings` の各項目にある。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, TypeVar

T = TypeVar("T")


def group_from_flat(group_type: type[T], source: Any, prefix: str) -> T:
    """`source` の `接頭辞＋項目名` の値を集めて、分野のクラスを作る。"""
    return group_type(**{field.name: getattr(source, prefix + field.name) for field in fields(group_type)})


@dataclass(frozen=True)
class LcdSettings:
    """ST7789 LCD の設定値。"""

    enabled: bool
    width: int
    height: int
    x_offset: int
    y_offset: int
    dc_pin: str
    cs_pin: str
    reset_pin: str
    baudrate: int
    font_path: str
    font_size: int


@dataclass(frozen=True)
class GreetingSettings:
    """起動時のあいさつの設定値。"""

    enabled: bool
    state_path: str


@dataclass(frozen=True)
class StartupSettings:
    """起動時の画面と音の設定値。"""

    splash_enabled: bool
    splash_seconds: float
    sound_enabled: bool
