"""ウェイクワードの監視が読む、16kHz の PCM16 の入力ストリーム。"""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from argos.hardware.audio_input_stream import stop_arecord
from argos.hardware.pcm16_resample import resample_pcm16
from argos.services.wakeword.listener_settings import SAMPLE_RATE

if TYPE_CHECKING:
    from argos.hardware.audio_input_stream import AudioInputSubscription

log = logging.getLogger(__name__)

# arecord が開けない機器はすぐ終わるので、少し待ってから生きているかを見る
ARECORD_START_CHECK_SECONDS = 0.1

# 止める合図を見逃さないよう、共有入力の読み取りは長く待たない
SHARED_READ_TIMEOUT_SECONDS = 1.0


class WakeWordInputStream:
    """ウェイクワードの監視が読む入力の共通の形。"""

    def read(self) -> bytes:
        """次の PCM16 のかたまりを返す。"""
        raise NotImplementedError

    def close(self) -> None:
        """入力を閉じる。"""
        raise NotImplementedError


class SharedWakeWordInputStream(WakeWordInputStream):
    """共有マイク入力の購読を、ウェイクワードの入力として扱う。"""

    def __init__(self, subscription: AudioInputSubscription) -> None:
        """購読を受け取る。"""
        self._subscription = subscription

    def read(self) -> bytes:
        """共有入力から、次の 16kHz の PCM のかたまりを読む。"""
        return self._subscription.read(timeout=SHARED_READ_TIMEOUT_SECONDS)

    def close(self) -> None:
        """共有入力の購読を解く。"""
        self._subscription.close()


class ArecordWakeWordInputStream(WakeWordInputStream):
    """専用の arecord プロセスを、ウェイクワードの入力として扱う。"""

    def __init__(self, proc: subprocess.Popen[bytes], bytes_per_chunk: int, capture_sample_rate: int) -> None:
        """プロセスと、1回に読む量・録音のサンプルレートを受け取る。"""
        self._proc = proc
        self._bytes_per_chunk = bytes_per_chunk
        self._capture_sample_rate = capture_sample_rate

    def read(self) -> bytes:
        """arecord から読み、16kHz の PCM に変換して返す。"""
        data = self._proc.stdout.read(self._bytes_per_chunk) if self._proc.stdout else b""
        if not data:
            raise RuntimeError("arecordの音声ストリームが終了しました")
        return resample_pcm16(data, self._capture_sample_rate, SAMPLE_RATE)

    def close(self) -> None:
        """専用の arecord プロセスを止める。"""
        stop_arecord(self._proc)


def open_arecord(devices: Sequence[str], capture_sample_rate: int) -> subprocess.Popen[bytes]:
    """候補の機器を順に試し、最初に開けた機器で raw の arecord を始める。どれも開けなければ例外を出す。"""
    last_error = ""
    for device in devices:
        cmd = ["arecord", "-D", device, "-f", "S16_LE", "-r", str(capture_sample_rate), "-c", "1", "-t", "raw", "-"]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            time.sleep(ARECORD_START_CHECK_SECONDS)
            if proc.poll() is None:
                log.info("ウェイクワード監視開始: %s", " ".join(cmd))
                return proc
            last_error = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
        except OSError as exc:
            last_error = str(exc)
    raise RuntimeError(f"ウェイクワード入力デバイスを開けません: {last_error}")
