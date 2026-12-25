"""16bit PCM の WAV を読む処理のテスト。"""

import io
import wave

from argos.hardware.pcm16_wav import read_pcm16_wav


def _wav_bytes(sample_width: int, frames: bytes, channels: int = 1) -> bytes:
    """テスト用の WAV を作る。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(channels)
        target.setsampwidth(sample_width)
        target.setframerate(16000)
        target.writeframes(frames)
    return buffer.getvalue()


def test_read_pcm16_wav_returns_format_and_chunks() -> None:
    """16bit の WAV は形式と音声を返し、指定フレームずつに分けられる。"""
    frames = bytes(range(20))
    wav = read_pcm16_wav(_wav_bytes(2, frames, channels=2))
    assert wav is not None
    assert (wav.framerate, wav.nchannels, wav.frames) == (16000, 2, frames)
    assert list(wav.chunks(2)) == [frames[0:8], frames[8:16], frames[16:20]]


def test_read_pcm16_wav_rejects_other_widths_and_broken_data() -> None:
    """16bit 以外と、WAV として読めないデータは None になる。"""
    assert read_pcm16_wav(_wav_bytes(1, b"\x00\x01")) is None
    assert read_pcm16_wav(b"not a wav") is None


def test_encode_mono_pcm16_wav_round_trips_and_clamps() -> None:
    """作った WAV は読み直せ、範囲外の値は 16bit に収まる。"""
    from argos.hardware.pcm16_wav import clamp_pcm16, encode_mono_pcm16_wav

    assert (clamp_pcm16(40000), clamp_pcm16(-40000), clamp_pcm16(5)) == (32767, -32768, 5)
    wav = read_pcm16_wav(encode_mono_pcm16_wav(b"\x01\x00\x02\x00", 8000))
    assert wav is not None
    assert (wav.framerate, wav.nchannels, wav.frames) == (8000, 1, b"\x01\x00\x02\x00")
