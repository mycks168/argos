"""PTT の押す・離す・取り消しで、録音を始めて会話の処理へ渡す。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.app_components import UtteranceRecorder
from argos.core.auth_coordinator import AuthCoordinator
from argos.core.input_handlers import InputOwner
from argos.core.speech_route import SpeechRoute
from argos.core.status_controller import StatusController
from argos.core.utterance_flags import UtteranceFlags
from argos.core.utterance_stream import UtteranceStreamHolder
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PttParts:
    """PTT の操作で使う部品。"""

    settings: Settings
    speech_route: SpeechRoute
    dashboard: DashboardState
    status: StatusController
    auth: AuthCoordinator
    flags: UtteranceFlags
    recorder: UtteranceRecorder
    utterance_streams: UtteranceStreamHolder
    owner: InputOwner


@dataclass(frozen=True)
class PttHooks:
    """PTT の操作から呼ぶ、ARGOS 側の操作。"""

    is_microphone_enabled: Callable[[], bool]
    disarm_followup: Callable[[], None]
    cancel_active_audio: Callable[[], int]
    start_processing: Callable[[], None]
    set_ready_or_locked: Callable[[], None]


class PttController:
    """母艦の PTT（本体・Bluetooth・製品別の入力）の操作を受け取る。"""

    def __init__(self, parts: PttParts, hooks: PttHooks) -> None:
        """部品と、ARGOS 側の操作を受け取る。"""
        self._parts = parts
        self._hooks = hooks

    def press(self) -> None:
        """PTT 押下時に録音を開始する。ウェイクワードの録音中なら、その録音を続ける。"""
        parts = self._parts
        parts.speech_route.use_mothership()
        parts.owner.clear()
        if not self._hooks.is_microphone_enabled():
            # マイクOFFでも録音・認証はしないが、スクリーンセーバーだけは解除する。
            log.info("マイクOFFのためPTT押下を無視します（画面のみ起こす）")
            parts.dashboard.wake_display()
            return
        log.info("PTT ON: 録音開始")
        self._hooks.disarm_followup()
        if parts.flags.wakeword_recording.is_set():
            self._extend_wakeword_recording()
            return
        generation = self._hooks.cancel_active_audio()
        is_locked = parts.auth.is_locked()
        parts.status.set(generation, "auth_listening" if is_locked else "listening")
        if is_locked:
            # ロック中はPTT押下のたびにアラート音を鳴らす（認証実績の有無に依らない）。
            parts.auth.play_lock_warning()
        stream = parts.utterance_streams.open(parts.settings.audio.sample_rate)
        if stream is None:
            parts.recorder.start()
        else:
            parts.recorder.start(on_audio=stream.feed)

    def _extend_wakeword_recording(self) -> None:
        """ウェイクワードの録音中に押されたら、別の録音を始めず、呼びかけと確かめた発話として続ける。"""
        flags = self._parts.flags
        log.info("ウェイクワード録音中のPTT押下を発話継続として扱います")
        flags.ptt_hold.set()
        flags.confirmed_by_ptt.set()
        flags.awaiting_verification.clear()
        generation = self._hooks.cancel_active_audio()
        self._parts.status.set(generation, "auth_listening" if self._parts.auth.is_locked() else "listening")

    def release(self) -> None:
        """PTT 解放時に録音を停止し、処理スレッドを開始する。"""
        parts = self._parts
        if not self._hooks.is_microphone_enabled():
            log.info("マイクOFFのためPTT解放を無視します")
            return
        log.info("PTT OFF: 録音停止と処理開始")
        if parts.flags.ptt_hold.is_set():
            log.info("ウェイクワード録音のPTT継続を解除します")
            parts.flags.ptt_hold.clear()
            return
        generation = parts.status.current_generation()
        parts.status.set(generation, "authenticating" if parts.auth.is_locked() else "transcribing")
        self._hooks.start_processing()

    def cancel(self) -> None:
        """処理中の音声入出力をキャンセルする。"""
        self._parts.owner.clear()
        log.info("キャンセル要求: 録音破棄と再生停止")
        self._parts.recorder.cancel()
        self._parts.utterance_streams.discard()
        self._hooks.cancel_active_audio()
        self._hooks.set_ready_or_locked()

    def is_recording(self) -> bool:
        """PTTの録音中、またはウェイクワード録音をPTTで継続中ならTrueを返す。"""
        return bool(self._parts.recorder.is_recording or self._parts.flags.ptt_hold.is_set())
