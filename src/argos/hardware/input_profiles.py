"""USB・BluetoothのLinux入力機器を、製品ID別の操作設定で扱う。"""

from __future__ import annotations

import fcntl
import logging
import math
import os
import select
import struct
import threading
import time
from pathlib import Path
from typing import Callable

from argos.config.input_profiles import Binding, InputProfile, product_id
from argos.hardware.evdev_keys import EV_KEY, EVENT, EVENTS_PER_READ

log = logging.getLogger(__name__)
EV_SYN = 0
SYN_DROPPED = 3
# 機器が見つからないとき・読めなくなったときに、探し直すまで待つ秒数
DEVICE_RETRY_SECONDS = 1
EVIOCGRAB = 0x40044590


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
