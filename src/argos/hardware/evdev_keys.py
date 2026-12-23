"""Linux の入力イベントデバイス（/dev/input/event*）からキーの押下を読む処理。"""

from __future__ import annotations

import os
import select
import struct
import threading
from collections.abc import Callable
from pathlib import Path

# struct input_event（time の秒・マイクロ秒、type、code、value）
EVENT = struct.Struct("@llHHi")
EV_KEY = 1
# 一度に読むイベントの数。多めに読んで、読み出しの回数を減らす。
EVENTS_PER_READ = 32
# 終了の合図を確かめる間隔
POLL_INTERVAL_SECONDS = 1


def read_key_events(
    path: Path,
    shutdown: threading.Event,
    on_key: Callable[[int, int], None],
    on_open: Callable[[], None] | None = None,
    on_close: Callable[[], None] | None = None,
) -> None:
    """機器が外れるか shutdown が立つまで、キーのイベント（code, value）を on_key へ渡す。

    on_open は開けた直後、on_close は読み終えたあとに呼ぶ。開けなかったときはどちらも呼ばない。
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if on_open is not None:
            on_open()
        _read_until_closed(fd, shutdown, on_key)
    finally:
        os.close(fd)
        if on_close is not None:
            on_close()


def _read_until_closed(fd: int, shutdown: threading.Event, on_key: Callable[[int, int], None]) -> None:
    """読み出せなくなるまでイベントを読み、キーのイベントだけを渡す。"""
    pending = b""
    while not shutdown.is_set():
        readable, _, _ = select.select([fd], [], [], POLL_INTERVAL_SECONDS)
        if not readable:
            continue
        chunk = os.read(fd, EVENT.size * EVENTS_PER_READ)
        if not chunk:
            return
        pending += chunk
        pending = _dispatch_complete_events(pending, on_key)


def _dispatch_complete_events(pending: bytes, on_key: Callable[[int, int], None]) -> bytes:
    """そろったイベントを順に処理し、途中で切れた残りを返す。"""
    while len(pending) >= EVENT.size:
        _seconds, _microseconds, kind, code, value = EVENT.unpack_from(pending)
        pending = pending[EVENT.size :]
        if kind == EV_KEY:
            on_key(code, value)
    return pending
