"""PCM16 の音声のかたまりを、採点や録音に使う形へ直す純粋な変換。"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from argos.services.wakeword.listener_settings import SAMPLE_RATE

if TYPE_CHECKING:
    from argos.value_types.array_types import FloatArray


def pcm16_samples(data: bytes) -> tuple[int, ...]:
    """PCM16 little-endianを整数サンプルへ変換する。"""
    sample_count = len(data) // 2
    if sample_count <= 0:
        return ()
    return struct.unpack(f"<{sample_count}h", data[: sample_count * 2])


def pcm16_frames_to_float(frames: list[bytes]) -> FloatArray:
    """PCM16フレーム列を16kHz float32波形へ変換する。"""
    import numpy as np

    if not frames:
        return np.array([], dtype=np.float32)
    audio = np.frombuffer(b"".join(frames), dtype=np.int16)
    if audio.size == 0:
        return np.array([], dtype=np.float32)
    return audio.astype(np.float32) / 32768.0


def pcm16_rms(data: bytes) -> float:
    """PCM16 chunkのRMS音量を返す。"""
    samples = pcm16_samples(data)
    if not samples:
        return 0.0
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def write_pcm16_frames_wav(path: Path, frames: list[bytes]) -> None:
    """PCM16 mono 16kHzフレームをWAVファイルへ書き込む。"""
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(b"".join(frames))
