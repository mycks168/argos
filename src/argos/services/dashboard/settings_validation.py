"""設定画面から届いた値を、項目の型・選択肢・範囲と今の値の型で確かめて、保存できる値に直す。"""

from __future__ import annotations

from collections.abc import Callable

from argos.services.dashboard.settings_catalog import (
    FIELD_BY_KEY,
    SettingsTable,
)

MAX_FREE_TEXT_CHARS = 10000


MAX_FIELD_TEXT_CHARS = 500


DEVICE_FIELD_TYPES = {"audio-input", "audio-output", "audio-input-list"}


def _validate_ptt_devices(value: object) -> object:
    """入力機器のプロファイルを、起動時と同じ解析で確かめる。"""
    import json

    from argos.hardware.input_profiles import parse_profiles

    parse_profiles(json.dumps(value, ensure_ascii=False))
    return value


# bool は int の派生型なので、真偽値の行を整数より先に置く
CURRENT_TYPE_RULES: tuple[tuple[type, Callable[[object], bool], str], ...] = (
    (bool, lambda value: isinstance(value, bool), "オンまたはオフ"),
    (int, lambda value: _is_plain_number(value) and isinstance(value, int), "整数"),
    (float, lambda value: _is_plain_number(value), "数値"),
    (list, lambda value: isinstance(value, list), "配列"),
    (dict, lambda value: isinstance(value, dict), "JSONオブジェクト"),
)


def _coerce_like_current(key: str, current: object, value: object) -> object:
    """既存値の型（真偽・整数・数値・配列・オブジェクト・文字列）に合わせて値を確かめる。"""
    for current_type, is_valid, kind in CURRENT_TYPE_RULES:
        if isinstance(current, current_type):
            _require(value, is_valid(value), f"{key}は{kind}で指定してください")
            return float(_plain_number(value, "")) if current_type is float else value
    is_text = isinstance(value, str) and len(value) <= MAX_FREE_TEXT_CHARS
    return _require(value, is_text, f"{key}は{MAX_FREE_TEXT_CHARS}文字以内で指定してください")


def _require(value: object, is_valid: bool, message: str) -> object:
    """条件を満たさなければ、利用者向けの文言で入力エラーにする。"""
    if not is_valid:
        raise ValueError(message)
    return value


def _is_plain_number(value: object) -> bool:
    """真偽値を除いた整数・小数かを返す。"""
    return not isinstance(value, bool) and isinstance(value, int | float)


def _plain_number(value: object, message: str) -> int | float:
    """真偽値を除いた整数・小数として返す。それ以外は入力エラーにする。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(message)
    return value


def validate_dynamic_value(key: str, current: object, value: object) -> object:
    """既存値の型に合わせて全設定エディターの入力を検証する。"""
    if key == "ptt.devices":
        return _validate_ptt_devices(value)
    field = FIELD_BY_KEY.get(key)
    if field is not None and field["type"] not in DEVICE_FIELD_TYPES:
        return _validate_value(field, value)
    return _coerce_like_current(key, current, value)


def _validate_boolean(field: SettingsTable, value: object) -> object:
    """オン・オフの項目を確かめる。"""
    return _require(value, isinstance(value, bool), f"{field['label']}はオンまたはオフで指定してください")


def _validate_text(field: SettingsTable, value: object) -> object:
    """文字の項目を確かめ、前後の空白を除く。"""
    if not isinstance(value, str) or len(value) > MAX_FIELD_TEXT_CHARS:
        raise ValueError(f"{field['label']}は{MAX_FIELD_TEXT_CHARS}文字以内で指定してください")
    return value.strip()


def _validate_select(field: SettingsTable, value: object) -> object:
    """選択式の項目を確かめる。"""
    return _require(value, value in _option_values(field), f"{field['label']}の選択肢が正しくありません")


def _validate_number(field: SettingsTable, value: object) -> object:
    """整数・数値の項目を、型と範囲で確かめる。"""
    label = field["label"]
    number = _plain_number(value, f"{label}は数値で指定してください")
    if field["type"] == "integer" and not isinstance(number, int):
        raise ValueError(f"{label}は整数で指定してください")
    minimum, maximum = _bounds(field)
    if number < minimum or number > maximum:
        raise ValueError(f"{label}は{field['min']}から{field['max']}で指定してください")
    return value


FIELD_VALIDATORS = {
    "boolean": _validate_boolean,
    "text": _validate_text,
    "select": _validate_select,
    "integer": _validate_number,
    "number": _validate_number,
}


def _validate_value(field: SettingsTable, value: object) -> object:
    """項目定義に従って値を検証し、保存用の型へ変換する。"""
    validator = FIELD_VALIDATORS.get(str(field["type"]))
    if validator is None:
        raise ValueError(f"{field['label']}の入力形式が未対応です")
    return validator(field, value)


def _option_values(field: SettingsTable) -> set[object]:
    """選択式の項目で、選べる値の集まりを返す。"""
    options = field.get("options", [])
    if not isinstance(options, list):
        return set()
    return {option.get("value") for option in options if isinstance(option, dict)}


def _bounds(field: SettingsTable) -> tuple[float, float]:
    """数値の項目の最小値と最大値を返す。決まっていなければ上下の制限なしとする。"""
    minimum, maximum = field.get("min"), field.get("max")
    lower = float(minimum) if isinstance(minimum, (int, float)) else float("-inf")
    upper = float(maximum) if isinstance(maximum, (int, float)) else float("inf")
    return lower, upper
