"""USB・BluetoothのLinux入力機器を、製品ID別の操作設定で扱う。"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import select
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from argos.hardware.evdev_keys import EV_KEY, EVENT, EVENTS_PER_READ

log = logging.getLogger(__name__)
EV_SYN = 0
SYN_DROPPED = 3
# 機器が見つからないとき・読めなくなったときに、探し直すまで待つ秒数
DEVICE_RETRY_SECONDS = 1
EVIOCGRAB = 0x40044590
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


def matches_device(path: Path, profiles: tuple[InputProfile, ...], input_root: Path = Path("/sys/class/input")) -> bool:
    """イベント番号に依存せず、製品IDで既に設定済みの機器か調べる。"""
    try:
        device = input_root / path.name / "device/id"
        identity = product_id(f"{(device / 'vendor').read_text().strip()}:{(device / 'product').read_text().strip()}")
    except (OSError, ValueError):
        return False
    return any(profile.id == identity for profile in profiles)


def find_devices(profile: InputProfile, input_root: Path = Path("/sys/class/input")) -> list[Path]:
    """製品IDとキー対応を照合し、複合機器の関連イベントノードを列挙する。"""
    found = []
    for event in sorted(input_root.glob("event*")):
        if not matches_device(event, (profile,), input_root):
            continue
        try:
            bitmap = int("".join(f"{int(word, 16):0{struct.calcsize('l') * 2}x}" for word in (event / "device/capabilities/key").read_text().split()), 16)
        except (OSError, ValueError):
            continue
        if any(bitmap & (1 << key) for key, binding in profile.bindings.items() if binding.action != "none"):
            found.append(Path("/dev/input") / event.name)
    return found


class _OpenedNodes:
    """監視中のイベントノードと、ノードごとの読み残しを持つ。"""

    def __init__(self, exclusive: bool) -> None:
        """他のアプリにも入力を渡さないか（exclusive）を保持する。"""
        self._exclusive = exclusive
        self.descriptors: dict[Path, int] = {}
        self.pending: dict[Path, bytes] = {}

    def open(self, path: Path) -> None:
        """ノードを開く。exclusive なら占有する。開けなければ記録だけして続ける。"""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            log.warning("入力機器を開けません: %s", path, exc_info=True)
            return
        try:
            if self._exclusive:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
        except OSError:
            os.close(fd)
            log.warning("入力機器を開けません: %s", path, exc_info=True)
            return
        self.descriptors[path], self.pending[path] = fd, b""


class ProfileInput:
    """設定済みキーを共通処理へ送り、抜き差しや複合入力機器を監視する。"""

    def __init__(self, profile: InputProfile, on_action: Callable[[str, int, int], None],
                 on_disconnect: Callable[[], None], shutdown: threading.Event,
                 clock: Callable[[], float] = time.monotonic) -> None:
        """機器設定と操作先を保持する。監視は start で始める。"""
        self.profile, self._on_action, self._on_disconnect = profile, on_action, on_disconnect
        self._shutdown, self._clock = shutdown, clock
        self._pressed: set[tuple[Path, int]] = set()
        self._accepted: dict[str, float] = {}
        self._last: dict[str, float] = {}
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"input-{profile.id}")

    def start(self) -> None:
        """監視スレッドを始める。"""
        self._thread.start()

    def handle_key(self, path: Path, code: int, value: int) -> None:
        """押下だけを1回扱い、PTTだけは対応する解放も送る。"""
        binding = self.profile.bindings.get(code)
        if binding is None or binding.action == "none" or value not in (0, 1):
            return
        key = (path, code)
        if value == 0:
            self._handle_release(key, binding)
            return
        if key in self._pressed:
            return
        held_ptt = self._is_ptt_held()
        self._pressed.add(key)
        now = self._clock()
        if not self._should_accept_press(binding, now, held_ptt):
            return
        self._accepted[binding.action] = now
        self._on_action(binding.action, 1, binding.amount)

    def _is_ptt_held(self) -> bool:
        """PTT のキーがどれか押されたままか返す。"""
        return any(self.profile.bindings[code].action == "ptt" for _, code in self._pressed)

    def _handle_release(self, key: tuple[Path, int], binding: Binding) -> None:
        """押していたキーの解放を扱う。PTT は、ほかの PTT キーも離れたときだけ録音を終える。"""
        if key not in self._pressed:
            return
        self._pressed.remove(key)
        if binding.action == "ptt" and not self._is_ptt_held():
            self._on_action(binding.action, 0, binding.amount)

    def _should_accept_press(self, binding: Binding, now: float, held_ptt: bool) -> bool:
        """連打の抑止と、PTT の重ね押しを考えて、この押下を操作として送るか決める。"""
        action = binding.action
        # スロット送り・戻しは方向を変えても回転が止まるまでまとめる。
        group = "slot" if action in {"slot_next", "slot_previous"} else action
        last_group = self._last.get("group:" + group)
        self._last["group:" + group] = now
        if binding.quiet_seconds and last_group is not None and now - last_group < binding.quiet_seconds:
            return False
        if binding.debounce_seconds and now - self._accepted.get(action, -math.inf) < binding.debounce_seconds:
            return False
        return not (action == "ptt" and held_ptt)

    def _run(self) -> None:
        """関連ノードをまとめて監視し、切断時は録音を安全に取り消す。"""
        nodes = _OpenedNodes(self.profile.exclusive)
        try:
            while not self._shutdown.is_set():
                self._sync_nodes(nodes)
                if not nodes.descriptors:
                    self._shutdown.wait(DEVICE_RETRY_SECONDS)
                    continue
                self._read_ready_nodes(nodes)
        finally:
            for path in list(nodes.descriptors):
                self._close(path, nodes)

    def _sync_nodes(self, nodes: _OpenedNodes) -> None:
        """抜かれたノードを閉じ、新しくつながったノードを開く。"""
        paths = set(find_devices(self.profile))
        for path in set(nodes.descriptors) - paths:
            self._close(path, nodes)
        for path in paths - set(nodes.descriptors):
            nodes.open(path)

    def _read_ready_nodes(self, nodes: _OpenedNodes) -> None:
        """読めるノードからイベントを読む。待てなくなったら、全部閉じて開き直す。"""
        try:
            readable, _, _ = select.select(list(nodes.descriptors.values()), [], [], DEVICE_RETRY_SECONDS)
        except OSError:
            for path in list(nodes.descriptors):
                self._close(path, nodes)
            self._shutdown.wait(DEVICE_RETRY_SECONDS)
            return
        for path, fd in list(nodes.descriptors.items()):
            if fd not in readable:
                continue
            try:
                self._read_node(path, fd, nodes)
            except OSError:
                self._close(path, nodes)

    def _read_node(self, path: Path, fd: int, nodes: _OpenedNodes) -> None:
        """1つのノードからイベントを読み、キーを処理する。切断やイベント欠落ではノードを閉じる。"""
        chunk = os.read(fd, EVENT.size * EVENTS_PER_READ)
        if not chunk:
            self._close(path, nodes)
            return
        nodes.pending[path] += chunk
        while len(nodes.pending[path]) >= EVENT.size:
            _seconds, _microseconds, kind, code, value = EVENT.unpack_from(nodes.pending[path])
            nodes.pending[path] = nodes.pending[path][EVENT.size:]
            if kind == EV_KEY:
                self.handle_key(path, code, value)
            elif kind == EV_SYN and code == SYN_DROPPED:
                # イベント欠落では押しっぱなしにせず、開き直して同期する。
                self._close(path, nodes)
                return

    def _close(self, path: Path, nodes: _OpenedNodes) -> None:
        """切断したノードを解放し、そのノードが押したキーの状態を捨てる。"""
        os.close(nodes.descriptors.pop(path))
        nodes.pending.pop(path, None)
        self._pressed = {key for key in self._pressed if key[0] != path}
        self._on_disconnect()
