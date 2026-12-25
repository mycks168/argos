"""外から届いた JSON の値を、使う側の型へ直す純粋な関数。"""

from __future__ import annotations


def to_float(value: object, default: float = 0.0) -> float:
    """数値か数値の文字列なら float にし、それ以外は default を返す。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        return float(value)
    except ValueError:
        return default


def to_optional_text(value: object) -> str | None:
    """値があれば文字列にし、None ならそのまま None を返す。"""
    return None if value is None else str(value)
