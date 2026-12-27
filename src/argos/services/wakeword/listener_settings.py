"""ウェイクワードの待ち受けに渡す設定のまとまり（入力・検知・録音・発話の終わり・呼び出し先）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from argos.hardware.audio_input_stream import AudioInputStream

SAMPLE_RATE = 16000


class RecordingReadyCallback(Protocol):
    """録音を終えたWAVを受け取る呼び出し先の形。"""

    def __call__(self, wav_path: str, followup: bool = False) -> None:
        """録音したWAVのパスを受け取る。"""


class DetectedCallback(Protocol):
    """検知を受けて、録音を始めてよいかを返す呼び出し先の形。"""

    def __call__(self, followup: bool = False) -> bool | None:
        """False を返すと録音を始めない。"""


class RecordingAudioCallback(Protocol):
    """録音中の音声を受け取る呼び出し先の形。"""

    def __call__(self, data: bytes, pre_roll: bool = False) -> None:
        """録音中の音声のかたまりを受け取る。"""


@dataclass(frozen=True)
class WakeWordInput:
    """音声を取る入力機器。共有の入力ストリームがあればそちらから読む。"""

    devices: tuple[str, ...]
    capture_sample_rate: int = SAMPLE_RATE
    audio_source: AudioInputStream | None = None


@dataclass(frozen=True)
class WakeWordDetection:
    """ウェイクワードの見つけ方（モデル・しきい値・採点の間隔）と、受付の方式。"""

    model_dir: str | Path
    threshold: float
    listen_mode: str = "wakeword"
    interval_seconds: float = 0.05
    chunk_ms: int = 80
    min_actual_seconds: float = 0.4
    score_log_path: str = ""
    embedding_hef_path: str = ""


@dataclass(frozen=True)
class UtteranceRecording:
    """検知したあとの発話の録り方。

    listen_wait_seconds は、検知のあと話し始めるのを待つ長さ。検知は呼びかけを言い終えてから
    遅れて届くので、検知の前の無音で発話の終わりを決めると、話し始める前に録音が閉じてしまう。
    followup_seconds は、返事のあとウェイクワードなしで受け付ける長さ。
    """

    min_seconds: float = 1.0
    listen_wait_seconds: float = 3.0
    max_seconds: float = 60.0
    silence_seconds: float = 1.0
    pre_roll_seconds: float = 3.0
    silence_rms_threshold: float = 200.0
    followup_seconds: float = 0.0


@dataclass(frozen=True)
class SpeechEndpoint:
    """発話の終わりの決め方。mode が vad なら Silero VAD で、そうでなければ音量で決める。"""

    mode: str = "vad"
    vad_model_path: str = ""
    vad_threshold: float = 0.35
    vad_start_seconds: float = 0.16
    vad_min_silence_seconds: float = 1.5
    vad_check_seconds: float = 0.32


@dataclass(frozen=True)
class WakeWordCallbacks:
    """待ち受けがアプリへ知らせる先。"""

    on_recording_ready: RecordingReadyCallback
    on_detected: DetectedCallback | None = None
    on_followup_expired: Callable[[], None] | None = None
    should_continue_recording: Callable[[], bool] | None = None
    on_recording_audio: RecordingAudioCallback | None = None
