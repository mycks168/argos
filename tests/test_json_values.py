"""JSON の値を使う側の型へ直す関数のテスト。"""

from argos.value_types.json_values import to_float, to_optional_text


def test_to_float_converts_numbers_and_numeric_text() -> None:
    """数値と数値の文字列は float になる。"""
    assert to_float(3) == 3.0
    assert to_float(1.5) == 1.5
    assert to_float("2.5") == 2.5


def test_to_float_returns_default_for_other_values() -> None:
    """数値として読めない値は既定値になる。"""
    assert to_float(None) == 0.0
    assert to_float(True, default=-1.0) == -1.0
    assert to_float("abc", default=9.0) == 9.0
    assert to_float([1]) == 0.0


def test_to_optional_text_keeps_none() -> None:
    """None はそのまま、ほかは文字列になる。"""
    assert to_optional_text(None) is None
    assert to_optional_text(12) == "12"
