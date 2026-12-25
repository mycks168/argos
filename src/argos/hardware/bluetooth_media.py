"""BluetoothメディアボタンのLinux入力イベントをARGOS操作へ変換する。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from argos.hardware.evdev_keys import read_key_events

log = logging.getLogger(__name__)
_PLAY_PAUSE = 164
_NEXT = 163
_PREVIOUS = 165


def find_media_device(mac: str, input_root: Path = Path("/sys/class/input")) -> Path | None:
    """Bluetoothアドレスに一致するイベントデバイスを探す。"""
    for event in sorted(input_root.glob("event*")):
        try:
            uniq = (event / "device/uniq").read_text().strip()
        except OSError:
            continue
        if uniq.casefold() == mac.casefold():
            return Path("/dev/input") / event.name
    return None


@dataclass(frozen=True)
class MediaButtonHandlers:
    """メディアボタンの操作ごとの呼び出し先（再生ボタンの押下・解放、次・前の曲、取り消し）。"""

    on_press: Callable[[], None]
    on_release: Callable[[], None]
    on_next: Callable[[], None]
    on_previous: Callable[[], None]
    on_cancel: Callable[[], None]


class BluetoothMediaInput:
    """再生の押下・解放と曲送りを監視し、再接続にも追従する。"""

    def __init__(
        self,
        mac: str,
        handlers: MediaButtonHandlers,
        shutdown: threading.Event,
        on_connection_change: Callable[[bool], None] | None = None,
        should_ignore_device: Callable[[Path], bool] | None = None,
    ) -> None:
        """監視する機器と各操作のコールバックを受け取る。"""
        self._mac = mac
        self._on_press = handlers.on_press
        self._on_release = handlers.on_release
        self._on_next = handlers.on_next
        self._on_previous = handlers.on_previous
        self._on_cancel = handlers.on_cancel
        self._shutdown = shutdown
        self._on_connection_change = on_connection_change or (lambda _connected: None)
        self._should_ignore_device = should_ignore_device or (lambda _path: False)
        self._pressed = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="bluetooth-media-input")
        self._thread.start()

    def _handle_key(self, code: int, value: int) -> None:
        """キー押下と解放を処理し、長押しの自動反復は無視する。"""
        if code == _PLAY_PAUSE:
            if value == 1 and not self._pressed:
                self._pressed = True
                self._on_press()
            elif value == 0 and self._pressed:
                self._pressed = False
                self._on_release()
        elif value == 1 and code == _NEXT:
            self._on_next()
        elif value == 1 and code == _PREVIOUS:
            self._on_previous()

    def _read_device(self, path: Path) -> None:
        """機器が切断されるか終了するまで入力イベントを読む。"""
        read_key_events(
            path,
            self._shutdown,
            self._handle_key,
            on_open=lambda: self._on_connection_change(True),
            on_close=self._handle_disconnected,
        )

    def _handle_disconnected(self) -> None:
        """切断を伝え、押したまま切れたボタンは取り消しにする。"""
        self._on_connection_change(False)
        if self._pressed:
            self._pressed = False
            self._on_cancel()

    def _run(self) -> None:
        """Bluetooth再接続時にイベントデバイスを探し直す。"""
        profile_connected = False
        while not self._shutdown.is_set():
            path = find_media_device(self._mac)
            ignored = path is not None and self._should_ignore_device(path)
            # 新設定がキーを処理していても、既存MAC設定の接続通知は維持する。
            if ignored != profile_connected:
                self._on_connection_change(ignored)
                profile_connected = ignored
            if path is not None and not ignored:
                try:
                    log.info("Bluetoothメディアボタンの監視を開始します: %s", path)
                    self._read_device(path)
                except Exception:
                    log.exception("Bluetoothメディアボタンの監視に失敗しました")
            self._shutdown.wait(0.1)
        if profile_connected:
            self._on_connection_change(False)
