"""16bit PCM の WAV を読み、小分けにして取り出す純粋な処理。"""

from __future__ import annotations

import io
import wave
from collections.abc import Iterator
from dataclasses import dataclass

PCM16_SAMPLE_WIDTH_BYTES = 2
PCM16_MIN = -32768
PCM16_MAX = 32767


@dataclass(frozen=True)
class Pcm16Wav:
    """16bit PCM の WAV の形式と、音声のバイト列。"""

    framerate: int
    nchannels: int
    frames: bytes

    def chunks(self, frame_count: int) -> Iterator[bytes]:
        """frame_count フレームずつ音声を返す。最後のかたまりは短いことがある。"""
        chunk_bytes = frame_count * self.nchannels * PCM16_SAMPLE_WIDTH_BYTES
        for offset in range(0, len(self.frames), chunk_bytes):
            yield self.frames[offset : offset + chunk_bytes]


def read_pcm16_wav(wav_data: bytes) -> Pcm16Wav | None:
    """WAV を読み、16bit PCM なら形式と音声を返す。読めないか 16bit でなければ None を返す。"""
    try:
        with wave.open(io.BytesIO(wav_data), "rb") as source:
            params = source.getparams()
            frames = source.readframes(params.nframes)
    except (wave.Error, EOFError):
        return None
    if params.sampwidth != PCM16_SAMPLE_WIDTH_BYTES:
        return None
    return Pcm16Wav(framerate=params.framerate, nchannels=params.nchannels, frames=frames)


def clamp_pcm16(sample: int) -> int:
    """16bit の範囲に収まるように値を切り詰める。"""
    return max(PCM16_MIN, min(PCM16_MAX, sample))


def encode_mono_pcm16_wav(frames: bytes, sample_rate: int) -> bytes:
    """モノラル 16bit PCM の音声を WAV にする。"""
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(PCM16_SAMPLE_WIDTH_BYTES)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(frames)
        return buffer.getvalue()
