"""入力イベントデバイスからキーを読む処理のテスト。"""

import threading
from pathlib import Path

from argos.hardware.evdev_keys import EV_KEY, EVENT, read_key_events


def test_read_key_events_passes_only_key_events_and_calls_hooks(tmp_path: Path) -> None:
    """キーのイベントだけを渡し、開いたあとと読み終えたあとに呼び出し先を呼ぶ。"""
    path = tmp_path / "event0"
    path.write_bytes(EVENT.pack(0, 0, EV_KEY, 164, 1) + EVENT.pack(0, 0, 2, 5, 1) + EVENT.pack(0, 0, EV_KEY, 164, 0)[:4])
    keys: list[tuple[int, int]] = []
    calls: list[str] = []
    read_key_events(
        path,
        threading.Event(),
        lambda code, value: keys.append((code, value)),
        on_open=lambda: calls.append("open"),
        on_close=lambda: calls.append("close"),
    )
    assert keys == [(164, 1)]
    assert calls == ["open", "close"]


def test_read_key_events_stops_when_shutdown_is_set(tmp_path: Path) -> None:
    """終了の合図が立っていれば、読まずに戻る。"""
    path = tmp_path / "event0"
    path.write_bytes(EVENT.pack(0, 0, EV_KEY, 164, 1))
    shutdown = threading.Event()
    shutdown.set()
    keys: list[tuple[int, int]] = []
    read_key_events(path, shutdown, lambda code, value: keys.append((code, value)))
    assert keys == []
