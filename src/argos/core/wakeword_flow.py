"""ウェイクワードの検知から、録った発話を確かめて会話へ渡すまでの流れ。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from argos.config.settings import Settings
from argos.core.app_components import UtteranceRecorder, audio_input_devices
from argos.core.auth_coordinator import AuthCoordinator
from argos.core.mothership_calls import MothershipCalls
from argos.core.speech_controller import SpeechController
from argos.core.speech_route import SpeechRoute
from argos.core.status_controller import StatusController
from argos.core.utterance_flags import UtteranceFlags
from argos.core.wakeword_acceptance import WakewordAcceptance
from argos.hardware.audio import AudioPlayer
from argos.hardware.audio_input_stream import AudioInputStream
from argos.hardware.recording import check_audio_level
from argos.services.dashboard.state import DashboardState
from argos.services.stt.stream import SttStreamUtterance
from argos.services.wakeword import (
    WakeWordListener,
)
from argos.services.wakeword.addressing import (
    OllamaAddressingJudge,
)
from argos.services.wakeword.listener_settings import (
    SAMPLE_RATE as WAKEWORD_SAMPLE_RATE,
)
from argos.services.wakeword.listener_settings import (
    RecordingAudioCallback,
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
    WakeWordDetection,
    WakeWordInput,
)

log = logging.getLogger(__name__)

# ウェイクワードの検知を受け付ける画面の状態。
READY_STATUSES = ("ready", "locked")


@dataclass(frozen=True)
class WakewordParts:
    """ウェイクワードの流れが使う部品。"""

    dashboard: DashboardState
    status: StatusController
    speech: SpeechController
    audio: AudioPlayer
    recorder: UtteranceRecorder
    speech_route: SpeechRoute
    auth: AuthCoordinator
    judge: OllamaAddressingJudge | None
    calls: MothershipCalls


@dataclass(frozen=True)
class WakewordHooks:
    """ウェイクワードの流れから呼ぶ、ARGOS 側の操作。"""

    is_microphone_enabled: Callable[[], bool]
    is_auth_locked: Callable[[], bool]
    cancel_active_audio: Callable[[], int]
    open_utterance_stream: Callable[[int], SttStreamUtterance | None]
    take_utterance_stream: Callable[[], SttStreamUtterance | None]
    on_recording_audio: RecordingAudioCallback | None
    transcribe: Callable[[str, SttStreamUtterance | None], str]
    handle_transcript: Callable[[str, SttStreamUtterance | None], None]
    greet: Callable[[], None]
    report_error: Callable[[str, Exception], None]
    remove_recording_file: Callable[[str], None]
    save_stream_debug: Callable[[str, SttStreamUtterance, str], None]
    set_ready_or_locked: Callable[[], None]
    start_worker: Callable[[Callable[[], None]], None]


class WakewordFlow:
    """ウェイクワードの監視を動かし、検知・録音・確かめ・会話への受け渡しを行う。"""

    def __init__(
        self,
        settings: Settings,
        parts: WakewordParts,
        hooks: WakewordHooks,
        flags: UtteranceFlags,
        shutdown: threading.Event,
    ) -> None:
        """設定・部品・ARGOS 側の操作・録音の印・停止の合図を受け取る。"""
        self._settings = settings
        self._parts = parts
        self._hooks = hooks
        self._flags = flags
        self._shutdown = shutdown
        self.listener: WakeWordListener | None = None
        self.acceptance = WakewordAcceptance(settings, parts.dashboard, parts.judge, flags, self._detected_score)

    def _detected_score(self) -> float | None:
        """直前に検知したときのスコアを返す。監視が無ければ None。"""
        return self.listener.last_detected_score if self.listener is not None else None

    def start(self, audio_source: AudioInputStream | None) -> None:
        """設定されていればウェイクワード監視を開始する。始められなければ知らせて続ける。"""
        if not self._settings.wakeword.enabled or self._settings.dry_run:
            return
        try:
            self.listener = self._create_listener(audio_source)
            self.listener.start()
            label = "VAD常時受付" if self._settings.listen_mode == "vad" else "ウェイクワード監視"
            self._parts.dashboard.add_notification("音声入力", f"{label}を開始しました。", source="ARGOS")
        except Exception as exc:
            log.exception("ウェイクワード監視を開始できません")
            self._hooks.report_error("ウェイクワード", exc)

    def _create_listener(self, audio_source: AudioInputStream | None) -> WakeWordListener:
        """設定から、ウェイクワードの監視を作る。"""
        settings = self._settings
        wakeword = settings.wakeword
        return WakeWordListener(
            WakeWordInput(
                devices=audio_input_devices(settings),
                capture_sample_rate=wakeword.capture_sample_rate,
                audio_source=audio_source,
            ),
            WakeWordDetection(
                model_dir=wakeword.model_dir,
                threshold=wakeword.threshold,
                listen_mode=settings.listen_mode,
                interval_seconds=wakeword.interval_seconds,
                chunk_ms=wakeword.chunk_ms,
                min_actual_seconds=wakeword.min_actual_seconds,
                score_log_path=wakeword.score_log_path,
                embedding_hef_path=wakeword.embedding_hef,
            ),
            WakeWordCallbacks(
                on_recording_ready=self.on_recording_ready,
                on_detected=self.on_detected,
                on_followup_expired=self.on_followup_expired,
                should_continue_recording=self._flags.ptt_hold.is_set,
                on_recording_audio=self._hooks.on_recording_audio,
            ),
            UtteranceRecording(
                min_seconds=wakeword.record_min_seconds,
                listen_wait_seconds=wakeword.listen_wait_seconds,
                max_seconds=wakeword.record_max_seconds,
                silence_seconds=wakeword.record_silence_seconds,
                pre_roll_seconds=wakeword.pre_roll_seconds,
                silence_rms_threshold=settings.silence_rms_threshold,
                followup_seconds=wakeword.followup_seconds,
            ),
            SpeechEndpoint(
                mode=wakeword.endpoint_mode,
                vad_model_path=wakeword.vad_model_path,
                vad_threshold=wakeword.vad_threshold,
                vad_start_seconds=wakeword.vad_start_seconds,
                vad_min_silence_seconds=wakeword.vad_min_silence_seconds,
                vad_check_seconds=wakeword.vad_check_seconds,
            ),
        )

    def stop(self) -> None:
        """ウェイクワードの監視を止める。"""
        if self.listener is not None:
            self.listener.stop()

    def disarm_followup(self) -> None:
        """追いかけ受付の窓を閉じる。PTT が押されたときに呼ぶ。"""
        if self.listener is not None:
            self.listener.disarm_followup()

    def on_detected(self, followup: bool = False) -> bool:
        """ウェイクワード検知時に画面状態と音声出力を録音向けへ切り替える。

        followup=True は追いかけ受付窓の中でウェイクワード無しに検知した発話を表す。
        この場合は継続受付状態からの遷移を許し、TTS直後のクールダウンも無視する。
        """
        if self._shutdown.is_set():
            return False
        self._parts.speech_route.use_mothership()
        reason = self._ignore_reason(followup)
        if reason:
            log.info("%s", reason)
            return False
        log.info("追いかけ受付の発話を受け取りました" if followup else "ウェイクワード検知を受け取りました")
        self._start_recording(followup)
        return True

    def _ignore_reason(self, followup: bool) -> str:
        """検知を受け付けない理由を返す。受け付けるなら空文字。"""
        if not self._hooks.is_microphone_enabled():
            return "マイクOFFのためウェイクワード検知を無視します"
        if self._parts.recorder.is_recording:
            return "PTT録音中のためウェイクワード検知を無視します"
        return self._status_ignore_reason(followup)

    def _status_ignore_reason(self, followup: bool) -> str:
        """画面の状態から、検知を受け付けない理由を返す。受け付けるなら空文字。"""
        # バージイン: AEC前提でTTS読み上げ中でも割り込みを許可する（追いかけ受付は対象外）。
        is_bargein = self._settings.wakeword.bargein_enabled and not followup
        status_code = self._parts.dashboard.status_code()
        acceptable = READY_STATUSES + (("followup",) if followup else ()) + (("speaking",) if is_bargein else ())
        if status_code not in acceptable:
            return f"受付可能状態ではないためウェイクワード検知を無視します: status={status_code}"
        return self._playback_ignore_reason(status_code, followup, is_bargein)

    def _playback_ignore_reason(self, status_code: str, followup: bool, is_bargein: bool) -> str:
        """読み上げ中・読み上げ直後に検知を受け付けない理由を返す。受け付けるなら空文字。"""
        if self._parts.audio.is_playing or status_code == "speaking":
            return self._bargein_ignore_reason(is_bargein)
        if not followup and not is_bargein and self._parts.speech.is_tts_cooldown_active():
            return "読み上げ直後のためウェイクワード検知を無視します"
        return ""

    def _bargein_ignore_reason(self, is_bargein: bool) -> str:
        """読み上げ中に割り込めない理由を返す。割り込めるなら空文字。"""
        if not is_bargein:
            return "読み上げ中のためウェイクワード検知を無視します"
        if self._parts.speech.is_speaking_wakeword():
            return "自己ウェイクワード読み上げ中のためバージインを抑止します"
        log.info("バージイン: 読み上げを止めて録音へ切り替えます")
        return ""

    def _start_recording(self, followup: bool) -> None:
        """録音中の印を立て、読み上げを止めて、録音中の表示にする。"""
        flags = self._flags
        self._parts.calls.begin()
        flags.wakeword_recording.set()
        flags.ptt_hold.clear()
        flags.confirmed_by_ptt.clear()
        if followup or self._settings.wakeword.verify == "off":
            flags.awaiting_verification.clear()
        else:
            flags.awaiting_verification.set()
        generation = self._hooks.cancel_active_audio()
        self._parts.status.set(generation, "auth_listening" if self._hooks.is_auth_locked() else "listening")
        self._hooks.open_utterance_stream(WAKEWORD_SAMPLE_RATE)

    def on_recording_ready(self, wav_path: str, followup: bool = False) -> None:
        """ウェイクワード後に録音されたWAVを処理スレッドへ渡す。"""
        self._flags.wakeword_recording.clear()
        self._flags.ptt_hold.clear()
        self._parts.calls.end_recording()
        stream = self._hooks.take_utterance_stream()
        if self._shutdown.is_set() or not self._hooks.is_microphone_enabled():
            if stream is not None:
                stream.close()
            self._parts.calls.settle(False)
            self._flags.awaiting_verification.clear()
            self._hooks.remove_recording_file(wav_path)
            return
        status = self._parts.status
        status.set(status.current_generation(), "authenticating" if self._hooks.is_auth_locked() else "transcribing")
        self._hooks.start_worker(partial(self.process_recording, wav_path, followup, stream))

    def on_followup_expired(self) -> None:
        """追いかけ受付窓が無音のまま締め切られたら通常の待機表示へ戻す。"""
        if self._shutdown.is_set():
            return
        if self._parts.dashboard.status_code() == "followup":
            self._hooks.set_ready_or_locked()

    def arm_followup(self) -> None:
        """応答のTTS後、認証済みなら追いかけ受付窓を開いて継続受付表示にする。"""
        if self.listener is None or self._settings.wakeword.followup_seconds <= 0:
            return
        if self._shutdown.is_set() or not self._hooks.is_microphone_enabled() or self._hooks.is_auth_locked():
            return
        # 直後に別の録音が始まっていたら継続受付窓は開かない
        if self._parts.recorder.is_recording or self._flags.wakeword_recording.is_set():
            return
        self.listener.arm_followup()
        self._parts.status.set(self._parts.status.current_generation(), "followup")

    def process_recording(
        self, wav_path: str, followup: bool = False, stream: SttStreamUtterance | None = None
    ) -> None:
        """ウェイクワード検知後のWAVをSTT、LLMエージェント、TTSの順に処理する。

        stream はストリーミングで送った同じ発話。あればその文字起こしと最初の返事を使う。
        """
        token = self._parts.status.current_generation()
        is_handled = False
        try:
            is_handled = self._handle_recording(wav_path, followup, stream, token)
        except Exception as exc:
            log.exception("ウェイクワード後の音声処理に失敗しました")
            self._parts.calls.settle(False)
            self._hooks.report_error("録音", exc)
            self._parts.speech.speak_status(f"処理に失敗しました。{exc}")
        finally:
            if stream is not None:
                stream.close()
                self._hooks.save_stream_debug(wav_path, stream, "followup" if followup else "wakeword")
            self._flags.clear_wakeword()
            self._hooks.remove_recording_file(wav_path)
            self._parts.status.finish(token)
        # 応答が完了したら、次の発話を待つ追いかけ受付窓を開く（継続会話）
        if is_handled:
            self.arm_followup()

    def _handle_recording(
        self, wav_path: str, followup: bool, stream: SttStreamUtterance | None, token: int
    ) -> bool:
        """文字起こしして確かめ、会話へ渡す。渡したらTrueを返す。"""
        level = check_audio_level(wav_path)
        log.info("ウェイクワード後録音音量: RMS=%.1f", level)
        try:
            transcript = self._hooks.transcribe(wav_path, stream)
        except Exception as exc:
            log.exception("ウェイクワード後の文字起こしに失敗しました")
            self._parts.calls.settle(False)
            self._hooks.report_error("文字起こし", exc)
            return False
        # 話しかけの判定（LLM）を待つと端末の返事が遅れるため、用件を聞き取れたかだけで、どちらが答えるかを決める。
        self._parts.calls.settle(self.acceptance.has_heard_request(transcript, followup))
        if not transcript:
            self._handle_empty_transcript(wav_path, followup, level, token)
            return False
        text = self.acceptance.accepted_text(wav_path, transcript, followup, level)
        if text is None or not self._parts.auth.ensure_authenticated(text, token):
            return False
        self._hooks.greet()
        self._hooks.handle_transcript(text, stream)
        return True

    def _handle_empty_transcript(self, wav_path: str, followup: bool, level: float, token: int) -> None:
        """文字起こしが空だったとき、ロック中なら顔認証を試し、そうでなければ誤検知として知らせる。"""
        log.info("ウェイクワード後の文字起こし結果が空でした: wav=%s RMS=%.1f", wav_path, level)
        # ロック中なら無言でも顔認証で解除を試す（PTT短押し想定）。
        if self._hooks.is_auth_locked():
            self._parts.auth.ensure_authenticated("", token)
            return
        if not followup:
            self.acceptance.save_false_positive(wav_path, "stt_empty", level)
        self._parts.dashboard.add_error_notification("文字起こし", "音声を認識できませんでした。")
