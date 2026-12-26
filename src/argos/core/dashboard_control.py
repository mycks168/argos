"""ダッシュボードからの操作（ミュート・音量・マイク・セッション）を ARGOS 本体へ反映する。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.app_components import UtteranceRecorder
from argos.core.speech_controller import SpeechController
from argos.core.utterance_flags import UtteranceFlags
from argos.core.utterance_stream import UtteranceStreamHolder
from argos.hardware.audio import AudioPlayer
from argos.services.agent.client import AgentClient
from argos.services.audio.volume_state import AudioStateStore
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

# 操作の結果として返す値。None のときは、音声とマイクの状態を返す。
ControlResult = dict[str, object] | None


def volume_from(payload: Mapping[str, object], current: int) -> int:
    """ダッシュボードの操作から音量を読む。無ければ今の音量、数として読めなければ ValueError。"""
    raw = payload.get("volume", current)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError(f"音量は数値で指定してください: {raw!r}")
    return int(raw)


@dataclass(frozen=True)
class ControlParts:
    """ダッシュボードの操作で使う部品。"""

    settings: Settings
    agent: AgentClient
    speech: SpeechController
    audio: AudioPlayer
    dashboard: DashboardState
    audio_state: AudioStateStore
    recorder: UtteranceRecorder
    utterance_streams: UtteranceStreamHolder
    flags: UtteranceFlags


@dataclass(frozen=True)
class ControlHooks:
    """ダッシュボードの操作から呼ぶ、ARGOS 側の操作。"""

    set_ready_or_locked: Callable[[], None]
    cancel_active_audio: Callable[[], object]
    request_restart: Callable[[], dict[str, object]]
    start_session_compaction: Callable[[], None]
    report_error: Callable[[str, Exception], None]


class DashboardControl:
    """ダッシュボードからの操作を受け、読み上げ・音量・マイク・セッションを変える。"""

    def __init__(self, parts: ControlParts, hooks: ControlHooks) -> None:
        """部品と、ARGOS 側の操作を受け取る。"""
        self._parts = parts
        self._hooks = hooks
        self._is_microphone_enabled = True
        self._actions: dict[str, Callable[[Mapping[str, object]], ControlResult]] = {
            "mute": lambda _payload: self.set_muted(True),
            "unmute": lambda _payload: self.set_muted(False),
            "toggle_mute": lambda _payload: self.set_muted(not parts.speech.is_muted()),
            "cancel_audio": lambda _payload: self._cancel_audio(),
            "set_volume": self._set_volume,
            "enable_microphone": lambda _payload: self.set_microphone_enabled(True),
            "disable_microphone": lambda _payload: self.set_microphone_enabled(False),
            "toggle_microphone": lambda _payload: self.set_microphone_enabled(not self._is_microphone_enabled),
            "reset_agent_session": lambda _payload: self._reset_agent_session(),
            "restart_argos": lambda _payload: hooks.request_restart(),
            "compact_agent_session": lambda _payload: self._compact_agent_session(),
        }

    def handle(self, payload: Mapping[str, object]) -> dict[str, object]:
        """ダッシュボードからの操作をARGOS本体へ反映し、反映後の状態を返す。"""
        action = str(payload.get("action", ""))
        run = self._actions.get(action)
        if run is None:
            raise ValueError(f"未対応の操作です: {action}")
        result = run(payload)
        return result if result is not None else self._audio_state()

    def is_microphone_enabled(self) -> bool:
        """マイク入力を受け付ける状態ならTrueを返す。"""
        return self._is_microphone_enabled

    def _audio_state(self) -> dict[str, object]:
        """音声とマイクの操作のあとに返す状態を作る。"""
        return {
            "muted": self._parts.speech.is_muted(),
            "volume": self._parts.audio.volume,
            "microphone_enabled": self._is_microphone_enabled,
        }

    def _cancel_audio(self) -> None:
        """鳴っている音と、鳴らす予定の音を止める。"""
        self._hooks.cancel_active_audio()

    def _set_volume(self, payload: Mapping[str, object]) -> None:
        """読み上げの音量を変えて保存する。"""
        audio = self._parts.audio
        volume = audio.set_volume(volume_from(payload, audio.volume))
        self._parts.dashboard.set_audio_volume(volume)
        self.save_audio_state()

    def set_muted(self, muted: bool) -> None:
        """読み上げのミュートを切り替えて保存する。"""
        dashboard = self._parts.dashboard
        is_changed = self._parts.speech.set_muted(muted)
        dashboard.set_audio_muted(muted)
        self.save_audio_state()
        if muted and dashboard.status_code() == "speaking":
            self._hooks.set_ready_or_locked()
        if is_changed:
            title, message = ("ミュート", "読み上げを一時停止しました。") if muted else ("ミュート解除", "読み上げを再開します。")
            dashboard.add_notification(title, message, source="ARGOS")

    def set_microphone_enabled(self, enabled: bool) -> None:
        """マイク入力の受け付けを切り替える。止めるときは、録りかけの音声を捨てる。"""
        is_changed = self._is_microphone_enabled != enabled
        self._is_microphone_enabled = enabled
        if not enabled:
            self._parts.recorder.cancel()
            self._parts.utterance_streams.discard()
            self._parts.flags.wakeword_recording.clear()
            self._parts.flags.ptt_hold.clear()
            self._hooks.set_ready_or_locked()
        self._parts.dashboard.set_microphone_enabled(enabled)
        if is_changed:
            title = "マイクON" if enabled else "マイクOFF"
            message = "マイク入力を受け付けます。" if enabled else "マイク入力を停止しました。"
            self._parts.dashboard.add_notification(title, message, source="ARGOS")

    def save_audio_state(self) -> None:
        """現在の読み上げ音量とミュート状態を保存する。"""
        try:
            self._parts.audio_state.save(self._parts.audio.volume, self._parts.speech.is_muted())
        except OSError as exc:
            log.exception("音声状態の保存に失敗しました")
            self._hooks.report_error("音声状態保存", exc)

    def _reset_agent_session(self) -> dict[str, object]:
        """今のスロットの次のエージェント呼び出しを、新しいセッションにする。"""
        agent = self._parts.agent
        name, provider = agent.current_name, agent.current_provider
        agent.reset_current()
        self._parts.dashboard.add_notification(
            "セッションリセット", f"{name} の次回エージェント呼び出しを新規セッションにします。", source="ARGOS"
        )
        return {
            "muted": self._parts.speech.is_muted(),
            "volume": self._parts.audio.volume,
            "session_reset": True,
            "slot": {"name": name, "provider": provider},
        }

    def _compact_agent_session(self) -> dict[str, object]:
        """会話履歴の引き継ぎを始める。引き継ぎが無効なら ValueError。"""
        if not self._parts.settings.conversation_memory.enabled:
            raise ValueError("会話履歴の引き継ぎが無効です")
        self._hooks.start_session_compaction()
        return {
            "muted": self._parts.speech.is_muted(),
            "volume": self._parts.audio.volume,
            "session_compaction_started": True,
        }
