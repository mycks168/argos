"""USB・Bluetooth の入力機器の操作設定（config.yaml の ptt.devices）の読み取りと検証。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

KEY_CODES = {
    "KEY_MUTE": 113, "KEY_VOLUMEDOWN": 114, "KEY_VOLUMEUP": 115,
    "KEY_PLAYPAUSE": 164, "KEY_NEXTSONG": 163, "KEY_PREVIOUSSONG": 165,
    "KEY_SPACE": 57, "KEY_ENTER": 28, "KEY_ESC": 1,
    **{f"KEY_F{i}": 58 + i for i in range(1, 11)},
    "KEY_F11": 87, "KEY_F12": 88,
    **{f"KEY_F{i}": 170 + i for i in range(13, 25)},
}


ACTIONS = {"ptt", "record_toggle", "cancel", "volume_up", "volume_down", "slot_next", "slot_previous", "none"}


# キーごとの割り当て。値は動作名か、待ち時間などを添えた表。
PRESETS: dict[str, dict[str, str | dict[str, str | float]]] = {
    "media_ptt": {"KEY_PLAYPAUSE": "ptt", "KEY_NEXTSONG": "slot_next", "KEY_PREVIOUSSONG": "slot_previous"},
    "media_knob": {
        "KEY_MUTE": {"action": "record_toggle", "debounce_seconds": 0.3},
        "KEY_VOLUMEUP": "volume_up", "KEY_VOLUMEDOWN": "volume_down",
        "KEY_NEXTSONG": {"action": "slot_next", "quiet_seconds": 0.8},
        "KEY_PREVIOUSSONG": {"action": "slot_previous", "quiet_seconds": 0.8},
    },
}


def product_id(value: str) -> str:
    """ベンダーIDと製品IDを正規化し、不正なIDは設定エラーにする。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{1,4}:[0-9a-fA-F]{1,4}", value.strip()):
        raise ValueError("入力機器のidはベンダーID:製品ID（例: 514c:8850）で指定してください")
    return ":".join(f"{int(part, 16):04x}" for part in value.strip().split(":"))


def key_code(value: object) -> int:
    """よく使うLinuxキー名、または数値キーコードを受け取る。"""
    if isinstance(value, str) and value in KEY_CODES:
        return KEY_CODES[value]
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError(f"未対応のキー名です: {value}。Linuxの数値キーコードも指定できます")
    code = int(str(value))
    if not 0 <= code <= 767:
        raise ValueError("キーコードは0〜767で指定してください")
    return code


def _seconds(value: object) -> float:
    """連打抑止の秒数を有限の非負値として検証する。"""
    try:
        # 数値でも文字列でもない値は、空文字と同じく変換できない値として扱う。
        seconds = float(value if isinstance(value, (int, float, str)) else "")
    except ValueError as exc:
        raise ValueError("入力の待ち時間は0以上の秒数で指定してください") from exc
    if isinstance(value, bool) or not math.isfinite(seconds) or not 0 <= seconds <= 60:
        raise ValueError("入力の待ち時間は0〜60秒で指定してください")
    return seconds


@dataclass(frozen=True)
class Binding:
    """1つのキーに割り当てる操作と連打抑止設定。"""

    action: str
    amount: int = 5
    debounce_seconds: float = 0
    quiet_seconds: float = 0


@dataclass(frozen=True)
class InputProfile:
    """同じ製品のUSB・Bluetooth機器に共通して適用する設定。"""

    id: str
    bindings: dict[int, Binding]
    name: str = ""
    exclusive: bool = False


PROFILE_FIELDS = {"id", "name", "preset", "exclusive", "bindings"}


BINDING_FIELDS = {"action", "amount", "debounce_seconds", "quiet_seconds"}


DEFAULT_VOLUME_STEP = 5


MAX_VOLUME_STEP = 100


def parse_profiles(raw: str) -> tuple[InputProfile, ...]:
    """JSON化されたptt.devicesを検証し、既定設定と個別割り当てをまとめる。"""
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("ptt.devicesは機器設定の配列で指定してください") from exc
    if not isinstance(items, list):
        raise ValueError("ptt.devicesは機器設定の配列で指定してください")
    profiles: list[InputProfile] = []
    seen: set[str] = set()
    for item in items:
        profile = _parse_profile(item)
        if profile.id in seen:
            raise ValueError(f"入力機器IDが重複しています: {profile.id}")
        seen.add(profile.id)
        profiles.append(profile)
    return tuple(profiles)


def _parse_profile(item: object) -> InputProfile:
    """機器1台分の設定を検証し、既定の割り当てに個別の割り当てを重ねる。"""
    if not isinstance(item, dict) or set(item) - PROFILE_FIELDS:
        raise ValueError("機器設定に未対応の項目があります")
    identity = product_id(item.get("id", ""))
    preset = item.get("preset", "")
    if not isinstance(preset, str) or preset not in {"", *PRESETS}:
        raise ValueError("入力機器のpresetはmedia_pttまたはmedia_knobです")
    overrides = item.get("bindings", {})
    exclusive = item.get("exclusive", False)
    name = item.get("name", "")
    if not isinstance(overrides, dict) or not isinstance(exclusive, bool) or not isinstance(name, str):
        raise ValueError("機器のbindingsはテーブル、exclusiveは真偽値、nameは文字列で指定してください")
    # 数値とキー名が同じキーを指していても、個別設定が既定値より優先される。
    bindings = {key_code(key): _parse_binding(spec) for key, spec in [*PRESETS.get(preset, {}).items(), *overrides.items()]}
    if not any(binding.action != "none" for binding in bindings.values()):
        raise ValueError("機器には1つ以上の有効なキー割り当てが必要です")
    return InputProfile(identity, bindings, name, exclusive)


def _parse_binding(spec: object) -> Binding:
    """キー1つの割り当てを検証する。動作名だけの文字列は {"action": 動作名} と同じに扱う。"""
    if isinstance(spec, str):
        spec = {"action": spec}
    if not isinstance(spec, dict) or set(spec) - BINDING_FIELDS:
        raise ValueError("キー設定に未対応の項目があります")
    action = spec.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError("キーのactionが未対応です")
    amount = spec.get("amount", DEFAULT_VOLUME_STEP)
    if type(amount) is not int or not 1 <= amount <= MAX_VOLUME_STEP:
        raise ValueError("音量のamountは1〜100の整数で指定してください")
    debounce, quiet = (_seconds(spec.get(field, 0)) for field in ("debounce_seconds", "quiet_seconds"))
    if action == "ptt" and (debounce or quiet):
        raise ValueError("pttの押下・解放には連打抑止を指定できません")
    return Binding(action, amount, debounce, quiet)
