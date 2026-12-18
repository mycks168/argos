"""分野ごとにまとめた設定値。

`Settings` の横並びの項目を、分野ごとの小さなクラスとして取り出すために使う。
段階的な整理の途中なので、値の元は今も `Settings` の各項目にある。
"""

from __future__ import annotations

from dataclasses import dataclass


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
