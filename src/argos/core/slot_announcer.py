"""スロット切替の案内を入力処理から分離し、最新の案内だけを残す。"""

from __future__ import annotations

import logging
import threading
from time import monotonic
from collections.abc import Callable

log = logging.getLogger(__name__)


class SlotAnnouncer:
    """連打中の案内をまとめ、合成中・再生中の古い案内を無効化する。"""

    def __init__(self, announce: Callable[[str, Callable[[], bool]], None], delay: float = 0.2) -> None:
        """案内処理と、最後の操作から待つ時間を保持する。"""
        self._announce = announce
        self._delay = delay
        self._condition = threading.Condition()
        self._pending: tuple[str, threading.Event, float] | None = None
        self._cancelled: threading.Event | None = None
        self._worker: threading.Thread | None = None

    def cancel(self) -> None:
        """進行中と待機中の案内を取り消す。実際の音声停止は呼び出し側が行う。"""
        with self._condition:
            if self._cancelled is not None:
                self._cancelled.set()
            self._pending = None
            self._condition.notify_all()

    def request(self, name: str) -> None:
        """最新のスロット名だけを予約し、入力元へすぐ戻る。"""
        with self._condition:
            if self._cancelled is not None:
                self._cancelled.set()
            cancelled = threading.Event()
            self._cancelled = cancelled
            self._pending = (name, cancelled, monotonic() + self._delay)
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, daemon=True, name="slot-announcer")
                self._worker.start()
            self._condition.notify_all()

    def _run(self) -> None:
        """合成を並列に増やさず、古い案内の終了後は最新の予約だけを処理する。"""
        while True:
            with self._condition:
                if self._pending is None:
                    self._worker = None
                    return
                name, cancelled, deadline = self._pending
                remaining = deadline - monotonic()
                if remaining > 0:
                    self._condition.wait(remaining)
                    continue
                self._pending = None
            if not cancelled.is_set():
                try:
                    self._announce(name, cancelled.is_set)
                except Exception:
                    log.exception("スロット切替の音声案内に失敗しました")
