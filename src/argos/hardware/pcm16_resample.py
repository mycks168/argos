"""PCM16 音声のサンプルレートを変える純粋な処理。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from argos.hardware.pcm16_wav import PCM16_MAX, PCM16_MIN

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt


def resample_pcm16(data: bytes, from_rate: int, to_rate: int) -> bytes:
    """PCM16 モノラルを指定サンプルレートへ変換する。整数分の1に下げるときは平均して間引く。"""
    if from_rate == to_rate:
        return data
    import numpy as np

    samples = np.frombuffer(data[: len(data) - (len(data) % 2)], dtype="<i2")
    if samples.size == 0:
        return b""
    if from_rate > to_rate and from_rate % to_rate == 0:
        return _downsample_by_average(samples, from_rate // to_rate)
    return _interpolate(samples, from_rate, to_rate)


def _downsample_by_average(samples: npt.NDArray[np.int16], ratio: int) -> bytes:
    """ratio 個ずつ平均して、サンプルレートを 1/ratio にする。"""
    import numpy as np

    usable = (samples.size // ratio) * ratio
    if usable <= 0:
        return b""
    downsampled = samples[:usable].reshape(-1, ratio).mean(axis=1)
    downsampled_bytes: bytes = np.clip(downsampled, PCM16_MIN, PCM16_MAX).astype("<i2").tobytes()
    return downsampled_bytes


def _interpolate(samples: npt.NDArray[np.int16], from_rate: int, to_rate: int) -> bytes:
    """線形補間で、任意のサンプルレートへ変える。"""
    import numpy as np

    duration = samples.size / float(from_rate)
    target_size = max(1, int(round(duration * to_rate)))
    source_index = np.linspace(0, samples.size - 1, num=samples.size, dtype=np.float32)
    target_index = np.linspace(0, samples.size - 1, num=target_size, dtype=np.float32)
    converted = np.interp(target_index, source_index, samples.astype(np.float32))
    converted_bytes: bytes = np.clip(converted, PCM16_MIN, PCM16_MAX).astype("<i2").tobytes()
    return converted_bytes
