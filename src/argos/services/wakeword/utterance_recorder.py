"""ウェイクワードを検知したあとの発話を、発話の終わり（VAD か音量）まで録って WAV にする。"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from argos.services.wakeword.listener_settings import (
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
)
from argos.services.wakeword.pcm16_frames import (
    pcm16_frames_to_float,
    pcm16_rms,
    write_pcm16_frames_wav,
)

if TYPE_CHECKING:
    from argos.services.wakeword.vad import SileroVadModel

log = logging.getLogger(__name__)

RECORDING_DIR = Path("/tmp/argos")
MIN_VAD_CHECK_SECONDS = 0.05


class UtteranceRecorder:
    """検知後の発話の録音。録りながら音声を呼び出し先へ渡し、PTT を押している間は録音を延ばす。"""

    def __init__(
        self,
        recording: UtteranceRecording,
        endpoint: SpeechEndpoint,
        callbacks: WakeWordCallbacks,
        *,
        load_vad_model: Callable[[], SileroVadModel | None],
        stop: threading.Event,
    ) -> None:
        """録り方・発話の終わりの決め方・呼び出し先と、VAD モデルの取り方・止める合図を受け取る。"""
        self._recording = recording
        self._endpoint = endpoint
        self._on_audio = callbacks.on_recording_audio
        self._should_continue = callbacks.should_continue_recording
        self._load_vad_model = load_vad_model
        self._stop = stop

    def record(
        self,
        read_chunk: Callable[[], bytes],
        pre_roll_frames: list[bytes] | None = None,
        *,
        is_after_wake_word: bool = False,
    ) -> str:
        """検知後の発話を無音または最大秒数までWAVへ保存する。

        is_after_wake_word は、呼びかけを検知したあとの録音であることを表す。このときだけ、
        検知のあと話し始めるのを listen_wait_seconds まで待つ。追いかけ受付や常時受付は、
        話し始めた音で録音を始めるので待たない。
        """
        wait_seconds = self._recording.listen_wait_seconds if is_after_wake_word else 0.0
        if self._endpoint.mode == "vad":
            vad_model = self._load_vad_model()
            if vad_model is not None:
                return self._record_vad(read_chunk, vad_model, pre_roll_frames, wait_seconds)
            log.warning("VADモデルを使えないためRMS終了判定へフォールバックします")
        return self._record_rms(read_chunk, pre_roll_frames, wait_seconds)

    def _record_rms(
        self, read_chunk: Callable[[], bytes], pre_roll_frames: list[bytes] | None, wait_seconds: float
    ) -> str:
        """検知後の発話をRMS無音判定または最大秒数までWAVへ保存する。"""
        frames: list[bytes] = list(pre_roll_frames or [])
        self._emit(frames, pre_roll=True)
        started_at = time.monotonic()
        silent_since: float | None = None
        has_heard_speech = False
        while not self._stop.is_set():
            try:
                model_data = read_chunk()
            except RuntimeError:
                break
            if self._should_extend():
                silent_since = None
            if not model_data:
                continue
            frames.append(model_data)
            self._emit([model_data])
            elapsed = time.monotonic() - started_at
            is_quiet = pcm16_rms(model_data) < self._recording.silence_rms_threshold
            has_heard_speech = has_heard_speech or not is_quiet
            if is_quiet and self._may_end_on_silence(elapsed, has_heard_speech or elapsed >= wait_seconds):
                silent_since = silent_since or time.monotonic()
                if time.monotonic() - silent_since >= self._recording.silence_seconds and not self._should_extend():
                    break
            else:
                silent_since = None
            if elapsed >= self._recording.max_seconds:
                break
        return _save_frames(frames)

    def _record_vad(
        self,
        read_chunk: Callable[[], bytes],
        vad_model: SileroVadModel,
        pre_roll_frames: list[bytes] | None,
        wait_seconds: float,
    ) -> str:
        """検知後の発話をVADの発話終了判定または最大秒数までWAVへ保存する。"""
        frames: list[bytes] = list(pre_roll_frames or [])
        self._emit(frames, pre_roll=True)
        samples = pcm16_frames_to_float(frames)
        started_at = time.monotonic()
        last_check = 0.0
        check_interval = max(MIN_VAD_CHECK_SECONDS, self._endpoint.vad_check_seconds)
        import numpy as np

        from argos.services.wakeword.vad import SAMPLE_RATE, ListenWindow, estimate_endpoint_from_vad

        window = ListenWindow(
            start_seconds=samples.size / SAMPLE_RATE,
            min_seconds=self._recording.min_seconds,
            wait_seconds=wait_seconds,
        )

        while not self._stop.is_set():
            try:
                model_data = read_chunk()
            except RuntimeError:
                break
            if not model_data:
                continue
            frames.append(model_data)
            self._emit([model_data])
            chunk_samples = pcm16_frames_to_float([model_data])
            samples = np.concatenate([samples, chunk_samples]) if samples.size else chunk_samples
            elapsed = time.monotonic() - started_at
            now = time.monotonic()
            if now - last_check >= check_interval:
                last_check = now
                probabilities = vad_model.predict(samples)
                end_seconds = estimate_endpoint_from_vad(
                    probabilities,
                    threshold=self._endpoint.vad_threshold,
                    min_silence_seconds=self._endpoint.vad_min_silence_seconds,
                    window=window,
                )
                if end_seconds is not None and not self._should_extend():
                    log.info("VAD発話終了: end=%.2fs elapsed=%.2fs", end_seconds, elapsed)
                    break
            if elapsed >= self._recording.max_seconds:
                log.info("VAD発話録音が最大秒数に到達しました: %.2fs", elapsed)
                break
        return _save_frames(frames)

    def _may_end_on_silence(self, elapsed: float, is_done_waiting: bool) -> bool:
        """検知のあとの経過秒から、無音で録音を終えてよい頃かを返す。"""
        return elapsed >= self._recording.min_seconds and is_done_waiting

    def _emit(self, frames: list[bytes], *, pre_roll: bool = False) -> None:
        """録音中の音声を呼び出し先へ渡す。失敗しても録音は続ける。"""
        if self._on_audio is None:
            return
        for frame in frames:
            try:
                self._on_audio(frame, pre_roll=pre_roll)
            except Exception:
                log.exception("録音中の音声を渡せませんでした")
                return

    def _should_extend(self) -> bool:
        """PTT押下などでウェイクワード後録音を継続すべきか返す。"""
        if self._should_continue is None:
            return False
        try:
            return bool(self._should_continue())
        except Exception:
            log.debug("録音継続判定に失敗しました", exc_info=True)
            return False


def _save_frames(frames: list[bytes]) -> str:
    """録った音声を一時フォルダの WAV に書き、そのパスを返す。何も録れていなければ空文字を返す。"""
    if not frames:
        return ""
    wav_path = RECORDING_DIR / f"wakeword-{time.time_ns()}-{uuid.uuid4().hex}.wav"
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    write_pcm16_frames_wav(wav_path, frames)
    return str(wav_path)
