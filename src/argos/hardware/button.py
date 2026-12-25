"""PTT ボタンの状態管理。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from threading import Lock, Timer
from typing import Callable

# 反応の良い有線ボタンで、普通の速さの2回押しを取りこぼさない値。
DEFAULT_DOUBLE_CLICK_MAX_PRESS_SECONDS = 0.35
DEFAULT_DOUBLE_CLICK_MAX_GAP_SECONDS = 0.50


@dataclass(frozen=True)
class DoubleClickTiming:
    """短押し・ダブルクリックとみなす時間の上限（秒）。

    間隔を長くするほど、1回押しの確定（録音の破棄や本人確認録音の受け渡し）もその分遅れる。
    """

    max_press_seconds: float = DEFAULT_DOUBLE_CLICK_MAX_PRESS_SECONDS
    max_gap_seconds: float = DEFAULT_DOUBLE_CLICK_MAX_GAP_SECONDS

    def __post_init__(self) -> None:
        """0以下の時間では判定が成り立たないため、設定の誤りとしてはじく。"""
        for name in ("max_press_seconds", "max_gap_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"PTTのダブルクリック判定の {name} は0より大きい秒数にしてください: {getattr(self, name)}")


class PttState(Enum):
    """PTT の現在状態。"""

    IDLE = "idle"
    LISTENING = "listening"
    BUSY = "busy"


@dataclass(frozen=True)
class PttHandlers:
    """ボタン操作を判定した結果を、アプリへ伝える先。"""

    on_press: Callable[[], None]
    on_release: Callable[[], None]
    on_double_click: Callable[[], None]
    on_cancel: Callable[[], None]


class ButtonPtt:
    """PTT ボタン押下とダブルクリックをアプリイベントへ変換する。"""

    def __init__(
        self,
        handlers: PttHandlers,
        should_record_short_press: Callable[[], bool] | None = None,
        timing: DoubleClickTiming | None = None,
    ) -> None:
        """コールバックと判定時間を受け取り、初期状態を作成する。"""
        self._on_press = handlers.on_press
        self._on_release = handlers.on_release
        self._on_double_click = handlers.on_double_click
        self._on_cancel = handlers.on_cancel
        self._should_record_short_press = should_record_short_press or (lambda: False)
        self._timing = timing or DoubleClickTiming()
        self._state = PttState.IDLE
        self._lock = Lock()
        self._press_started_at = 0.0
        self._last_quick_release_at = 0.0
        self._pending_short_release_timer: Timer | None = None
        self._double_click_candidate_without_recording = False

    @property
    def state(self) -> PttState:
        """現在の PTT 状態を返す。"""
        return self._state

    def mark_busy(self) -> None:
        """Codex/TTS 処理中として状態を更新する。"""
        with self._lock:
            self._state = PttState.BUSY

    def mark_idle(self) -> None:
        """処理中なら待機状態へ戻す。"""
        with self._lock:
            if self._state == PttState.BUSY:
                self._state = PttState.IDLE

    def cancel(self) -> None:
        """入力機器の切断時に録音を破棄し、次の押下を受けられる状態へ戻す。"""
        with self._lock:
            active = self._state == PttState.LISTENING or self._pending_short_release_timer is not None
            if self._pending_short_release_timer is not None:
                self._pending_short_release_timer.cancel()
                self._pending_short_release_timer = None
            self._double_click_candidate_without_recording = False
            self._last_quick_release_at = 0.0
            self._state = PttState.IDLE
        if active:
            self._on_cancel()

    def handle_press(self) -> None:
        """物理ボタン押下イベントを処理する。"""
        callback: Callable[[], None] | None = None
        with self._lock:
            now = time.monotonic()
            self._press_started_at = now
            if self._pending_short_release_timer is not None:
                gap = now - self._last_quick_release_at
                if gap < self._timing.max_gap_seconds:
                    self._pending_short_release_timer.cancel()
                    self._pending_short_release_timer = None
                    self._double_click_candidate_without_recording = True
                    self._state = PttState.LISTENING
                    return
            if self._state == PttState.BUSY:
                self._state = PttState.LISTENING
                callback = self._on_press
            elif self._state != PttState.IDLE:
                return
            else:
                self._state = PttState.LISTENING
                callback = self._on_press
        if callback is not None:
            callback()

    def handle_release(self) -> None:
        """物理ボタン解放イベントを処理する。"""
        with self._lock:
            if self._state != PttState.LISTENING:
                return
            now = time.monotonic()
            callbacks, timer_to_start = self._release_actions(now, now - self._press_started_at)
        if timer_to_start:
            timer_to_start.start()
        for callback in callbacks:
            callback()

    def _release_actions(self, now: float, duration: float) -> tuple[list[Callable[[], None]], Timer | None]:
        """押していた長さから、離したときに呼ぶ処理と、始めるタイマーを決める。ロックの内側で呼ぶ。"""
        if self._double_click_candidate_without_recording:
            return self._candidate_release_actions(duration), None
        if duration >= self._timing.max_press_seconds:
            self._state = PttState.BUSY
            return [self._on_release], None
        self._state = PttState.IDLE
        if self._should_record_short_press():
            self._last_quick_release_at = now
            timer = Timer(self._timing.max_gap_seconds, self._finish_deferred_short_release)
            self._pending_short_release_timer = timer
            return [], timer
        return self._short_release_actions(now), None

    def _candidate_release_actions(self, duration: float) -> list[Callable[[], None]]:
        """録音せずにダブルクリックを待っていた2回目の押下を離したときの処理を決める。"""
        self._double_click_candidate_without_recording = False
        self._state = PttState.IDLE
        self._last_quick_release_at = 0.0
        if duration < self._timing.max_press_seconds:
            return [self._on_cancel, self._on_double_click]
        return [self._on_cancel]

    def _short_release_actions(self, now: float) -> list[Callable[[], None]]:
        """短押しを離したときの処理を決める。前の短押しから間がなければダブルクリックにする。"""
        gap = now - self._last_quick_release_at
        if gap < self._timing.max_gap_seconds:
            self._last_quick_release_at = 0.0
            return [self._on_cancel, self._on_double_click]
        self._last_quick_release_at = now
        return [self._on_cancel]

    def _finish_deferred_short_release(self) -> None:
        """ダブルクリック猶予後、短押し録音を本人確認処理へ渡す。"""
        callback: Callable[[], None] | None = None
        with self._lock:
            if self._pending_short_release_timer is None:
                return
            self._pending_short_release_timer = None
            self._last_quick_release_at = 0.0
            if self._state == PttState.IDLE:
                self._state = PttState.BUSY
                callback = self._on_release
        if callback is not None:
            callback()
