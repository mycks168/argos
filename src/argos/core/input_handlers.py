"""製品別入力（USB・Bluetooth のノブやボタン）の操作を、ARGOS の操作へつなぐ。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial

from argos.config.double_click import DoubleClickTiming
from argos.config.input_profiles import InputProfile
from argos.hardware.button import ButtonPtt, PttHandlers
from argos.hardware.input_profiles import ProfileInput

# ノブで音量を回し終えてから保存するまでの秒数。回している間の書き込みをまとめるため。
VOLUME_SAVE_DELAY_SECONDS = 1.0


class InputOwner:
    """いまの録音を始めた製品別入力の機器。その機器だけが録音を止められるようにする。

    本体や Bluetooth の PTT で録音を始めたときは、どの機器のものでもない（None）。
    """

    def __init__(self) -> None:
        """どの機器も録音していない状態で始める。"""
        self.identity: str | None = None

    def clear(self) -> None:
        """録音を始めた機器を忘れる。"""
        self.identity = None


@dataclass(frozen=True)
class InputActions:
    """入力機器の操作を受け取る ARGOS 側の操作。"""

    press: Callable[[], None]
    release: Callable[[], None]
    cancel: Callable[[], None]
    next_slot: Callable[[], None]
    previous_slot: Callable[[], None]
    change_volume: Callable[[int], None]
    is_recording: Callable[[], bool]
    is_auth_locked: Callable[[], bool]


class ProfileInputs:
    """製品別入力をまとめて見張り、録音はそれを始めた機器だけが止められるようにする。"""

    def __init__(self, actions: InputActions, timing: DoubleClickTiming, owner: InputOwner) -> None:
        """ARGOS 側の操作と、2回押しの判定時間と、録音を始めた機器の記録を受け取る。"""
        self._actions = actions
        self._timing = timing
        self._buttons: dict[str, ButtonPtt] = {}
        self._inputs: list[ProfileInput] = []
        self._owner = owner

    def start(self, profiles: Iterable[InputProfile], shutdown: threading.Event) -> None:
        """製品ID別の設定で、USB・Bluetooth共通の入力監視を起動する。"""
        for profile in profiles:
            identity = profile.id
            self._buttons[identity] = self._create_button(identity)
            profile_input = ProfileInput(
                profile, partial(self.on_action, identity), partial(self.disconnected, identity), shutdown
            )
            profile_input.start()
            self._inputs.append(profile_input)

    def _create_button(self, identity: str) -> ButtonPtt:
        """その機器の押す・離す・2回押し・取り消しを受け取る PTT ボタンを作る。"""
        return ButtonPtt(
            PttHandlers(
                on_press=lambda: self.record(identity, is_pressed=True),
                on_release=lambda: self.record(identity, is_pressed=False),
                on_double_click=self._actions.next_slot,
                on_cancel=lambda: self.cancel_record(identity),
            ),
            should_record_short_press=self._actions.is_auth_locked,
            timing=self._timing,
        )

    def mark_idle(self) -> None:
        """発話の処理が終わったことを、どの機器のボタンにも知らせる。"""
        for button in self._buttons.values():
            button.mark_idle()

    def record(self, identity: str, *, is_pressed: bool) -> None:
        """別機器で始めた録音を奪わず、所有する機器だけが停止・送信する。"""
        if is_pressed:
            if self._actions.is_recording():
                return
            self._actions.press()
            if self._actions.is_recording():
                self._owner.identity = identity
        elif self._owner.identity == identity:
            self._owner.clear()
            self._actions.release()

    def cancel_record(self, identity: str) -> None:
        """その機器で始めた録音だけを取り消す。"""
        if self._owner.identity == identity:
            self._owner.clear()
            self._actions.cancel()

    def disconnected(self, identity: str) -> None:
        """切断時はPTTタイマーと、その機器の録音を取り消す。"""
        self._buttons[identity].cancel()
        self.cancel_record(identity)

    def on_action(self, identity: str, action: str, value: int, amount: int) -> None:
        """入力方式によらない共通操作を、ARGOS の操作へ渡す。"""
        if action == "ptt":
            button = self._buttons[identity]
            (button.handle_press if value else button.handle_release)()
        elif action == "record_toggle":
            self.record(identity, is_pressed=not self._actions.is_recording())
        elif action in {"volume_up", "volume_down"}:
            self._actions.change_volume(amount if action == "volume_up" else -amount)
        else:
            self._run_simple_action(action)

    def _run_simple_action(self, action: str) -> None:
        """引数の要らない操作（スロットの切り替え・取り消し）を行う。知らない操作は何もしない。"""
        simple_actions = {
            "slot_next": self._actions.next_slot,
            "slot_previous": self._actions.previous_slot,
            "cancel": self._actions.cancel,
        }
        run = simple_actions.get(action)
        if run is not None:
            run()


class VolumeSaveDebouncer:
    """音量を変えてから少し待って保存する。続けて変えたら待ち直す。"""

    def __init__(self, save: Callable[[], None]) -> None:
        """保存する処理を受け取る。"""
        self._save = save
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def schedule(self) -> None:
        """保存を予約し直す。"""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(VOLUME_SAVE_DELAY_SECONDS, self._save)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        """保存待ちがあれば、待たずに今すぐ保存する。終了の前に呼ぶ。"""
        with self._lock:
            timer = self._timer
            self._timer = None
        if timer is not None and timer.is_alive():
            timer.cancel()
            self._save()

    @property
    def is_pending(self) -> bool:
        """保存待ちがあればTrueを返す。"""
        with self._lock:
            return self._timer is not None
