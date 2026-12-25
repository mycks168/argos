"""ウェイクワードで受け付けた発話の、呼びかけの確かめ方（config.yaml の wakeword.verify）。"""

from __future__ import annotations

from typing import Literal

WakewordVerifyMode = Literal["off", "wakeword", "intent"]


VERIFY_MODES: tuple[WakewordVerifyMode, ...] = ("off", "wakeword", "intent")


YAML_OFF_AS_BOOLEAN = "false"


def parse_verify_mode(value: str) -> WakewordVerifyMode:
    """設定値を呼びかけの確かめ方に変換する。"""
    normalized = value.strip().lower()
    # config.yaml に引用符なしで `verify: off` と書くと、YAML では真偽値の false として読まれるため
    if normalized == YAML_OFF_AS_BOOLEAN:
        return "off"
    if normalized not in VERIFY_MODES:
        raise ValueError(f"wakeword.verify は {', '.join(VERIFY_MODES)} のいずれかを指定してください: {value}")
    return normalized
