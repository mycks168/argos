"""LiveKit形式ONNXモデルを使ったウェイクワード検知。"""

from __future__ import annotations

import logging
import math
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from argos.hardware.audio_input_stream import stop_arecord
from argos.services.wakeword.input_stream import (
    ArecordWakeWordInputStream,
    SharedWakeWordInputStream,
    WakeWordInputStream,
    open_arecord,
)
from argos.services.wakeword.listener_settings import (
    SAMPLE_RATE,
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
    WakeWordDetection,
    WakeWordInput,
)
from argos.services.wakeword.model import LiveKitWakeWordModel, load_default_threshold
from argos.services.wakeword.pcm16_frames import (
    pcm16_frames_to_float,
    pcm16_rms,
    pcm16_samples,
)
from argos.services.wakeword.score_log import append_score_log
from argos.services.wakeword.streaming_scorer import StreamingWakeWordScorer
from argos.services.wakeword.utterance_recorder import UtteranceRecorder

if TYPE_CHECKING:
    from argos.services.wakeword.vad import SileroVadModel

log = logging.getLogger(__name__)

# 追いかけ受付窓を開いてから、発話として数え始めるまでの秒数。読み上げの残響を自分の発話と取り違えないため
FOLLOWUP_SETTLE_SECONDS = 0.3
SCORE_LOG_INTERVAL_SECONDS = 1.0


@dataclass
class _StreamProgress:
    """ストリーム検知の途中経過（採点に使える音の量と、採点・スコア記録の時刻）。"""

    last_score_log: float
    actual_samples: int = 0
    last_predict: float = 0.0
    best_score_since_log: float = 0.0


@dataclass(frozen=True)
class _ListenContext:
    """検知中に使う入力ストリーム・採点器・録音の前置き用の音声をまとめたもの。"""

    stream: WakeWordInputStream
    scorer: StreamingWakeWordScorer
    raw_ring: deque[bytes]

    def reset(self) -> None:
        """採点器と前置き用の音声を捨て、次の検知をまっさらな状態から始める。"""
        self.scorer.reset()
        self.raw_ring.clear()


class WakeWordListener:
    """ALSA入力を常時監視し、検知後の発話WAVをコールバックへ渡す。"""

    def __init__(
        self,
        audio: WakeWordInput,
        detection: WakeWordDetection,
        callbacks: WakeWordCallbacks,
        recording: UtteranceRecording | None = None,
        endpoint: SpeechEndpoint | None = None,
    ) -> None:
        """監視対象デバイスと検知後録音の条件を保持する。

        callbacks.on_recording_audio を渡すと、検知後に録音する音声を、録りながら順に渡す
        （stt-gateway へストリーミングで送るため）。検知より前の先読み分は
        pre_roll=True を付けて渡す。
        """
        recording = recording or UtteranceRecording()
        endpoint = endpoint or SpeechEndpoint()
        self._devices = tuple(device for device in audio.devices if device)
        if not self._devices:
            raise ValueError("ウェイクワード入力デバイス候補が空です")
        if detection.listen_mode not in {"wakeword", "vad"}:
            raise ValueError(f"未対応の音声受付モードです: {detection.listen_mode}")
        self._capture_sample_rate = max(1, int(audio.capture_sample_rate))
        self._audio_source = audio.audio_source
        self._apply_detection(detection)
        self._apply_callbacks(callbacks)
        self._pre_roll_seconds = recording.pre_roll_seconds
        self._silence_rms_threshold = recording.silence_rms_threshold
        self._followup_seconds = max(0.0, recording.followup_seconds)
        self._apply_endpoint(endpoint)
        # 最後に検知したときのスコア。正例の候補に、どれだけ確かな検知だったかを残すため。
        self.last_detected_score: float | None = None
        # 追いかけ受付窓の締め切り時刻（monotonic）。0.0 は窓が閉じている状態。
        self._followup_deadline = 0.0
        # 発話として数え始める時刻と、窓を開く前に溜まった音声を捨てる必要があるか
        self._followup_listen_from = 0.0
        self._followup_reset_pending = False
        self._vad_model: SileroVadModel | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        # テストで差し替えられるよう、VAD モデルはこの待ち受けから読み込ませる
        self._recorder = UtteranceRecorder(
            recording, endpoint, callbacks, load_vad_model=lambda: self._load_vad_model(), stop=self._stop
        )

    def _apply_detection(self, detection: WakeWordDetection) -> None:
        """ウェイクワードの見つけ方を取り込む。"""
        self._model_dir = Path(detection.model_dir).expanduser()
        self._listen_mode = detection.listen_mode
        self._threshold = detection.threshold
        self._interval_seconds = detection.interval_seconds
        self._chunk_ms = detection.chunk_ms
        self._min_actual_seconds = detection.min_actual_seconds
        score_log_path = detection.score_log_path
        self._score_log_path = Path(score_log_path).expanduser() if score_log_path.strip() else None
        hef_path = detection.embedding_hef_path
        self._embedding_hef_path = Path(hef_path).expanduser() if hef_path.strip() else ""

    def _apply_callbacks(self, callbacks: WakeWordCallbacks) -> None:
        """アプリへ知らせる先を取り込む。"""
        self._on_recording_ready = callbacks.on_recording_ready
        self._on_detected = callbacks.on_detected
        self._on_followup_expired = callbacks.on_followup_expired

    def _apply_endpoint(self, endpoint: SpeechEndpoint) -> None:
        """発話の終わりの決め方を取り込む。"""
        self._vad_model_path = endpoint.vad_model_path
        self._vad_threshold = endpoint.vad_threshold
        self._vad_start_seconds = max(0.0, endpoint.vad_start_seconds)
        self._vad_check_seconds = endpoint.vad_check_seconds

    def start(self) -> None:
        """バックグラウンドで監視を開始する。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """監視を停止する。"""
        self._stop.set()
        proc, self._proc = self._proc, None
        stop_arecord(proc)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)

    def arm_followup(self) -> None:
        """TTS応答後、一定時間ウェイクワード無しで次の発話を受け付ける窓を開く。

        読み上げの残響が消えるまで（FOLLOWUP_SETTLE_SECONDS）は発話として数えず、
        窓を開く前に溜まった音声（ARGOS 自身の読み上げを含む）は録音の前置きに使わない。
        """
        if self._followup_seconds <= 0:
            return
        self._followup_listen_from = time.monotonic() + FOLLOWUP_SETTLE_SECONDS
        self._followup_deadline = self._followup_listen_from + self._followup_seconds
        self._followup_reset_pending = True

    def disarm_followup(self) -> None:
        """追いかけ受付の窓を閉じる。"""
        self._followup_deadline = 0.0

    def _run(self) -> None:
        """モデルを読み込んで、停止要求まで監視を続ける。"""
        if self._listen_mode == "vad":
            self._run_vad()
            return
        try:
            model = LiveKitWakeWordModel(
                classifier_path=self._model_dir / "argos.onnx",
                mel_path=self._model_dir / "melspectrogram.onnx",
                embedding_path=self._model_dir / "embedding_model.onnx",
                embedding_hef_path=self._embedding_hef_path,
            )
            threshold = load_default_threshold(self._model_dir, self._threshold)
        except Exception:
            log.exception("ウェイクワードモデルを初期化できません")
            return

        while not self._stop.is_set():
            try:
                self._run_stream(model, threshold)
            except Exception:
                log.exception("ウェイクワード監視が失敗しました。再試行します")
                if self._stop.wait(2.0):
                    return

    def _run_vad(self) -> None:
        """Silero VADで発話開始を監視し、ウェイクワードなしで録音する。"""
        vad_model = self._load_vad_model()
        if vad_model is None:
            log.error("VADモデルを初期化できないため常時受付を開始できません")
            return
        while not self._stop.is_set():
            try:
                self._run_vad_stream(vad_model)
            except Exception:
                log.exception("VAD常時受付が失敗しました。再試行します")
                if self._stop.wait(2.0):
                    return

    def _run_vad_stream(self, vad_model: SileroVadModel) -> None:
        """rawストリームを読み、VAD発話開始後の音声を既存処理へ渡す。"""
        stream = self._open_input_stream()
        pre_roll_chunks = max(1, int(self._pre_roll_seconds * 1000 / self._chunk_ms))
        raw_ring: deque[bytes] = deque(maxlen=pre_roll_chunks)
        detect_chunks = max(1, math.ceil(self._vad_start_seconds * 1000 / self._chunk_ms))
        detect_ring: deque[bytes] = deque(maxlen=detect_chunks)
        last_check = 0.0
        try:
            while not self._stop.is_set():
                data = stream.read()
                if not data:
                    continue
                raw_ring.append(data)
                detect_ring.append(data)
                now = time.monotonic()
                if len(detect_ring) < detect_chunks or now - last_check < self._vad_check_seconds:
                    continue
                last_check = now
                probabilities = vad_model.predict(pcm16_frames_to_float(list(detect_ring)))
                if probabilities.size == 0 or not bool((probabilities >= self._vad_threshold).all()):
                    continue
                log.info("VAD常時受付で発話を検知しました")
                accepted = self._on_detected is None or self._on_detected(followup=True) is not False
                pre_roll = list(raw_ring)
                raw_ring.clear()
                detect_ring.clear()
                if not accepted:
                    continue
                wav_path = self._recorder.record(stream.read, pre_roll_frames=pre_roll)
                if wav_path:
                    self._on_recording_ready(wav_path, followup=True)
        finally:
            stream.close()

    def _run_stream(self, model: LiveKitWakeWordModel, threshold: float) -> None:
        """rawストリームを読みながら検知する。"""
        stream = self._open_input_stream()
        scorer = model.create_scorer()
        pre_roll_chunks = max(1, int(self._pre_roll_seconds * 1000 / self._chunk_ms))
        raw_ring: deque[bytes] = deque(maxlen=pre_roll_chunks)
        progress = _StreamProgress(last_score_log=time.monotonic())
        try:
            while not self._stop.is_set():
                data = stream.read()
                if not data:
                    continue
                raw_ring.append(data)
                if self._followup_deadline and self._handle_followup(data, stream, scorer, raw_ring):
                    progress.actual_samples = 0
                    continue
                score = self._next_score(scorer, data, progress, threshold)
                if score is not None and score >= threshold:
                    self._handle_wake_word(score, threshold, _ListenContext(stream, scorer, raw_ring), progress)
        finally:
            stream.close()

    def _next_score(
        self, scorer: StreamingWakeWordScorer, data: bytes, progress: _StreamProgress, threshold: float
    ) -> float | None:
        """音声を採点器へ渡し、採点する頃合いならスコアを返す。まだなら None を返す。"""
        samples = pcm16_samples(data)
        scorer.push(samples)
        progress.actual_samples += len(samples)
        now = time.monotonic()
        has_enough_audio = progress.actual_samples >= int(SAMPLE_RATE * self._min_actual_seconds)
        if not has_enough_audio or now - progress.last_predict < self._interval_seconds:
            return None
        progress.last_predict = now
        score = scorer.score()
        progress.best_score_since_log = max(progress.best_score_since_log, score)
        log.debug("ウェイクワードスコア: %.4f threshold=%.4f", score, threshold)
        if now - progress.last_score_log >= SCORE_LOG_INTERVAL_SECONDS:
            self._append_score_log(progress.best_score_since_log, threshold, detected=False)
            progress.best_score_since_log = 0.0
            progress.last_score_log = now
        return score

    def _handle_wake_word(
        self, score: float, threshold: float, context: _ListenContext, progress: _StreamProgress
    ) -> None:
        """ウェイクワードを検知したら、アプリ側が受け付けたときだけ続きの発話を録音する。"""
        log.info("ウェイクワード検知: score=%.4f threshold=%.4f", score, threshold)
        self.last_detected_score = score
        self._append_score_log(score, threshold, detected=True)
        self._followup_deadline = 0.0
        if self._on_detected is not None and self._on_detected() is False:
            log.info("ウェイクワード検知をアプリ側で無視しました")
            context.reset()
            progress.actual_samples = 0
            return
        wav_path = self._recorder.record(
            context.stream.read, pre_roll_frames=list(context.raw_ring), is_after_wake_word=True
        )
        context.reset()
        if wav_path:
            self._on_recording_ready(wav_path)

    def _handle_followup(
        self, data: bytes, stream: WakeWordInputStream, scorer: StreamingWakeWordScorer, raw_ring: deque[bytes]
    ) -> bool:
        """追いかけ受付窓を判定する。録音を起こした、または窓を閉じたら True を返す。

        窓が開いている間は無音のうちは False を返して通常のウェイクワード検知も
        続ける。発話（RMSが無音しきい値以上）を検知したらウェイクワード無しで録音し、
        締め切りを過ぎたら on_followup_expired を呼んで窓を閉じる。
        """
        context = _ListenContext(stream, scorer, raw_ring)
        if self._followup_reset_pending:
            self._followup_reset_pending = False
            context.reset()
        now = time.monotonic()
        if now < self._followup_listen_from:
            # 残響が消えるまでの音声は、発話の検知にも録音の前置きにも使わない
            raw_ring.clear()
            return False
        if now >= self._followup_deadline:
            self._close_followup()
            return True
        if pcm16_rms(data) < self._silence_rms_threshold:
            return False
        self._record_followup(context)
        return True

    def _close_followup(self) -> None:
        """追いかけ受付の締め切りを過ぎたので窓を閉じ、アプリへ知らせる。"""
        self._followup_deadline = 0.0
        if self._on_followup_expired is not None:
            self._on_followup_expired()

    def _record_followup(self, context: _ListenContext) -> None:
        """追いかけ受付で発話が始まったら、アプリ側が受け付けたときだけ録音する。"""
        self._followup_deadline = 0.0
        log.info("追いかけ受付の発話を検知しました")
        accepted = self._on_detected is None or self._on_detected(followup=True) is not False
        pre_roll = list(context.raw_ring)
        context.reset()
        if not accepted:
            return
        wav_path = self._recorder.record(context.stream.read, pre_roll_frames=pre_roll)
        if wav_path:
            self._on_recording_ready(wav_path, followup=True)

    def _append_score_log(self, score: float, threshold: float, *, detected: bool) -> None:
        """tmpfs上の調査用ファイルへウェイクワードスコアを追記する。"""
        if self._score_log_path is not None:
            append_score_log(self._score_log_path, score, threshold, detected=detected)

    def _open_arecord(self) -> subprocess.Popen[bytes]:
        """候補デバイスからarecord raw入力を開始する。"""
        return open_arecord(self._devices, self._capture_sample_rate)

    def _open_input_stream(self) -> WakeWordInputStream:
        """共有入力または専用arecordから16kHz PCMストリームを開く。"""
        if self._audio_source is not None:
            subscription = self._audio_source.subscribe()
            return SharedWakeWordInputStream(subscription)
        proc = self._open_arecord()
        self._proc = proc
        chunk_size = max(1, int(self._capture_sample_rate * self._chunk_ms / 1000))
        bytes_per_chunk = chunk_size * 2
        return ArecordWakeWordInputStream(proc, bytes_per_chunk, self._capture_sample_rate)

    def _load_vad_model(self) -> SileroVadModel | None:
        """Silero VADモデルを遅延読み込みする。"""
        if self._vad_model is not None:
            return self._vad_model
        from argos.services.wakeword.vad import SileroVadModel, find_default_vad_model

        model_path = Path(self._vad_model_path).expanduser() if self._vad_model_path else find_default_vad_model(self._model_dir)
        try:
            self._vad_model = SileroVadModel(model_path)
        except Exception:
            log.exception("Silero VADモデルを初期化できません: %s", model_path)
            return None
        return self._vad_model

