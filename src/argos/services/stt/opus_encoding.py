"""録音した PCM16 を、stt-gateway へ送る Opus の生パケットにする。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import numpy.typing as npt


# libopus がそのまま受け付けるサンプリングレート。これ以外は 16kHz に変換してから送る。
OPUS_SAMPLE_RATES = (8000, 12000, 16000, 24000, 48000)


OPUS_FALLBACK_SAMPLE_RATE = 16000


class OpusPacket(bytes):
    """端末が作った Opus の生パケット。作り直さずにそのまま送る。"""


def parse_bitrate(value: str | int) -> int:
    """"24k" のようなビットレート表記を bps の整数に変換する。"""
    text = str(value).strip().lower()
    if not text:
        raise ValueError("ビットレートが空です")
    if text.endswith("k"):
        return int(float(text[:-1]) * 1000)
    return int(text)


def resample_pcm16_linear(data: bytes, from_rate: int, to_rate: int) -> bytes:
    """PCM16 モノラルを線形補間で別のサンプリングレートに変換する。"""
    if from_rate == to_rate:
        return data
    samples = np.frombuffer(data[: len(data) - (len(data) % 2)], dtype="<i2")
    if samples.size == 0:
        return b""
    target_size = max(1, int(round(samples.size * to_rate / from_rate)))
    source_index = np.arange(samples.size, dtype=np.float64)
    target_index = np.linspace(0, samples.size - 1, num=target_size)
    converted = np.interp(target_index, source_index, samples.astype(np.float64))
    return np.clip(converted, -32768, 32767).astype("<i2").tobytes()


class OpusPacketEncoder:
    """PCM16 モノラルを Opus の生パケット（コンテナなし）に変換する。

    Opus は決まった長さ（20ms）のフレーム単位でしか符号化できないため、
    半端な音声は次の入力まで持ち越し、flush() で無音を足して出し切る。
    """

    def __init__(self, sample_rate: int, bitrate: int) -> None:
        """入力のサンプリングレートとビットレートから、エンコーダを用意する。"""
        import av

        self._input_rate = int(sample_rate)
        self._rate = self._input_rate if self._input_rate in OPUS_SAMPLE_RATES else OPUS_FALLBACK_SAMPLE_RATE
        codec = av.CodecContext.create("libopus", "w")
        codec.sample_rate = self._rate
        codec.layout = "mono"
        codec.format = "s16"
        codec.bit_rate = int(bitrate)
        codec.open()
        self._av = av
        self._codec = codec
        self._frame_size = int(codec.frame_size or self._rate // 50)
        self._pending = np.zeros(0, dtype="<i2")
        self._pts = 0

    def encode(self, pcm: bytes) -> list[bytes]:
        """PCM16 を足し、符号化できたパケットを順に返す。"""
        data = resample_pcm16_linear(pcm, self._input_rate, self._rate)
        if data:
            self._pending = np.concatenate([self._pending, np.frombuffer(data, dtype="<i2")])
        packets: list[bytes] = []
        while self._pending.size >= self._frame_size:
            chunk, self._pending = self._pending[: self._frame_size], self._pending[self._frame_size :]
            packets.extend(self._encode_frame(chunk))
        return packets

    def flush(self) -> list[bytes]:
        """持ち越した音声に無音を足して符号化し、エンコーダに残ったパケットも出し切る。"""
        packets: list[bytes] = []
        if self._pending.size:
            padded = np.zeros(self._frame_size, dtype="<i2")
            padded[: self._pending.size] = self._pending
            self._pending = np.zeros(0, dtype="<i2")
            packets.extend(self._encode_frame(padded))
        packets.extend(bytes(packet) for packet in self._codec.encode(None))
        return packets

    def _encode_frame(self, samples: npt.NDArray[np.int16]) -> list[bytes]:
        """1 フレーム分の音声を符号化する。"""
        frame = self._av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = self._rate
        frame.pts = self._pts
        self._pts += samples.size
        return [bytes(packet) for packet in self._codec.encode(frame)]


def packets_for(item: object, encoder: OpusPacketEncoder) -> list[bytes]:
    """送り待ちの1つを、送る Opus パケットにする。端末が作ったパケットはそのまま送る。"""
    if isinstance(item, OpusPacket):
        return [bytes(item)]
    if isinstance(item, bytes):
        return list(encoder.encode(item))
    return []
