"""PTT の録音（arecord で直接録る方式と、共有マイク入力から録る方式）と、録音ファイルの後始末。"""

from __future__ import annotations

import logging
import math
import os
import signal
import struct
import subprocess
import threading
import time
import uuid
import wave
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

from typing_extensions import override

from argos.hardware.audio_device_selection import select_available_input_device
from argos.hardware.audio_input_stream import AudioInputStream, AudioInputSubscription

log = logging.getLogger(__name__)


WAV_PATH = "/tmp/argos/utterance.wav"


WAV_PREFIX = "utterance-"


STALE_RECORDING_SECONDS = 60 * 60


STT_LEADING_SILENCE_SECONDS = 0.2


STT_TRAILING_SILENCE_SECONDS = 0.5


class PttRecorder(Protocol):
    """PTT 録音の呼び出し方。共有ストリームから切り出す方式と arecord で録る方式の両方が満たす。"""

    @property
    def is_recording(self) -> bool:
        """録音中か返す。"""

    def start(self, on_audio: Callable[[bytes], None] | None = None) -> None:
        """録音を開始する。on_audio を渡すと、録りながら音声を受け取れる（対応する方式のみ）。"""

    def stop(self) -> str:
        """録音を止め、WAV のパスを返す。"""

    def cancel(self) -> None:
        """録音を捨てる。"""


class StreamRecorder(PttRecorder):
    """共有マイクストリームからPTT録音用WAVを切り出す。"""

    def __init__(self, source: AudioInputStream, sample_rate: int) -> None:
        """共有入力とWAVサンプルレートを保持する。"""
        self._source = source
        self._sample_rate = sample_rate
        self._wav_path = WAV_PATH
        self._subscription: AudioInputSubscription | None = None
        self._frames: list[bytes] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._recording = False
        self._lock = threading.Lock()
        self._on_audio: Callable[[bytes], None] | None = None

    @property
    def is_recording(self) -> bool:
        """共有ストリームから録音中か返す。"""
        with self._lock:
            return self._recording

    def start(self, on_audio: Callable[[bytes], None] | None = None) -> None:
        """共有ストリームから録音を開始する。

        on_audio を渡すと、録音した音声チャンクを、録りながら順に渡す
        （stt-gateway へストリーミングで送るため）。
        """
        with self._lock:
            if self._recording:
                log.warning("録音開始をスキップしました: 既に共有ストリーム録音中です")
                return
            recording_dir = Path(WAV_PATH).parent
            recording_dir.mkdir(parents=True, exist_ok=True)
            self._wav_path = str(recording_dir / f"{WAV_PREFIX}{time.time_ns()}-{uuid.uuid4().hex}.wav")
            self._frames = []
            self._on_audio = on_audio
            self._stop.clear()
            self._subscription = self._source.subscribe()
            self._recording = True
            self._thread = threading.Thread(target=self._record_loop, daemon=True)
            self._thread.start()
        log.info("共有ストリーム録音開始: %s", self._wav_path)

    def stop(self) -> str:
        """録音を停止し、WAVパスを返す。"""
        with self._lock:
            if not self._recording:
                return self._wav_path
            self._recording = False
            thread = self._thread
            subscription = self._subscription
        self._stop.set()
        if thread is not None:
            thread.join(timeout=3)
        if subscription is not None:
            subscription.close()
        frames = self._frames
        if not frames:
            raise RuntimeError("共有ストリーム録音データが空です")
        _write_pcm16_wav(Path(self._wav_path), frames, self._sample_rate)
        _pad_wav_silence(self._wav_path, STT_LEADING_SILENCE_SECONDS, STT_TRAILING_SILENCE_SECONDS)
        with self._lock:
            self._subscription = None
            self._thread = None
        return self._wav_path

    def cancel(self) -> None:
        """録音を破棄して停止する。"""
        with self._lock:
            was_recording = self._recording
            self._recording = False
            thread = self._thread
            subscription = self._subscription
        if not was_recording:
            log.info("録音キャンセル: 共有ストリーム録音はありません")
            return
        self._stop.set()
        if thread is not None:
            thread.join(timeout=2)
        if subscription is not None:
            subscription.close()
        with self._lock:
            self._subscription = None
            self._thread = None
            self._frames = []
        _remove_file_quietly(self._wav_path)

    def _record_loop(self) -> None:
        """購読した音声チャンクをWAV用フレームへ蓄積する。"""
        subscription = self._subscription
        if subscription is None:
            return
        while not self._stop.is_set():
            data = subscription.read(timeout=0.2)
            if data:
                self._frames.append(data)
                self._emit_audio(data)

    def _emit_audio(self, data: bytes) -> None:
        """録音した音声チャンクを呼び出し先へ渡す。失敗しても録音は続ける。"""
        on_audio = self._on_audio
        if on_audio is None:
            return
        try:
            on_audio(data)
        except Exception:
            log.exception("録音中の音声を渡せませんでした")


def check_audio_level(wav_path: str) -> float:
    """16bit PCM WAV の RMS 音量を返す。"""
    try:
        with wave.open(wav_path, "rb") as wav_file:
            raw = wav_file.readframes(wav_file.getnframes())
    except (wave.Error, OSError):
        return 0.0
    sample_count = len(raw) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", raw[: sample_count * 2])
    return math.sqrt(sum(sample * sample for sample in samples) / sample_count)


class Recorder(PttRecorder):
    """arecord プロセスを制御して PTT 録音を行う。"""

    def __init__(self, device: str | Iterable[str], sample_rate: int) -> None:
        """録音デバイス候補とサンプリングレートを保持する。"""
        self._devices = (device,) if isinstance(device, str) else tuple(device)
        if not self._devices:
            raise ValueError("録音デバイス候補が空です")
        self._device = self._devices[0]
        self._sample_rate = sample_rate
        self._proc: subprocess.Popen[bytes] | None = None
        self._wav_path = WAV_PATH

    @property
    def is_recording(self) -> bool:
        """録音プロセスが生きているか返す。"""
        return self._proc is not None and self._proc.poll() is None

    @override
    def start(self, on_audio: Callable[[bytes], None] | None = None) -> None:
        """録音を開始する。

        arecord でファイルへ直接録るため、録りながら音声を渡すこと（on_audio）はできない。
        引数は StreamRecorder と呼び出し方をそろえるためだけにある。
        """
        if self.is_recording:
            log.warning("録音開始をスキップしました: 既に arecord が動作中です")
            return
        recording_dir = Path(WAV_PATH).parent
        recording_dir.mkdir(parents=True, exist_ok=True)
        self._wav_path = str(recording_dir / f"{WAV_PREFIX}{time.time_ns()}-{uuid.uuid4().hex}.wav")
        self._device = select_available_input_device((self._device, *self._devices))
        cmd = [
            "arecord",
            "-D",
            self._device,
            "-f",
            "S16_LE",
            "-r",
            str(self._sample_rate),
            "-c",
            "1",
            "-t",
            "wav",
            self._wav_path,
        ]
        log.info("録音開始: %s", " ".join(cmd))
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def stop(self) -> str:
        """録音を停止し、WAV パスを返す。"""
        proc = self._proc
        if proc is None:
            return self._wav_path
        wav_path = self._wav_path
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=2)
        finally:
            self._proc = None
        stderr = ""
        if proc.stderr:
            stderr = proc.stderr.read().decode(errors="replace").strip()
        if not os.path.exists(wav_path):
            raise RuntimeError(f"録音ファイルが作成されませんでした。device={self._device}, stderr={stderr}")
        file_size = os.path.getsize(wav_path)
        if file_size < 100:
            raise RuntimeError(f"録音ファイルが小さすぎます。size={file_size}, device={self._device}, stderr={stderr}")
        if proc.returncode not in (0, -signal.SIGINT):
            if _is_expected_arecord_interrupt(stderr):
                log.debug("arecord は SIGINT 停止時に code=%s を返しましたが、WAV は作成済みです", proc.returncode)
            else:
                raise RuntimeError(f"arecord が失敗しました。device={self._device}, code={proc.returncode}, stderr={stderr}")
        _repair_wav_header(wav_path)
        _pad_wav_silence(wav_path, STT_LEADING_SILENCE_SECONDS, STT_TRAILING_SILENCE_SECONDS)
        return wav_path

    def cancel(self) -> None:
        """録音を破棄して停止する。"""
        proc = self._proc
        if proc is None:
            log.info("録音キャンセル: 動作中の arecord はありません")
            return
        log.info("録音キャンセル: arecord を停止します")
        try:
            proc.kill()
            proc.wait(timeout=2)
        except OSError:
            pass
        self._proc = None
        _remove_file_quietly(self._wav_path)


def cleanup_stale_recordings(max_age_seconds: int = STALE_RECORDING_SECONDS) -> int:
    """古い録音一時ファイルを削除し、削除数を返す。"""
    recording_dir = Path(WAV_PATH).parent
    if not recording_dir.exists():
        return 0
    threshold = time.time() - max_age_seconds
    removed = 0
    for path in recording_dir.glob(f"{WAV_PREFIX}*.wav"):
        try:
            if path.stat().st_mtime < threshold:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            log.warning("古い録音ファイルを削除できませんでした: %s: %s", path, exc)
    return removed


def _remove_file_quietly(path: str) -> None:
    """不要になった録音ファイルを存在する場合だけ削除する。"""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("録音ファイルを削除できませんでした: %s: %s", path, exc)


def _pad_wav_silence(wav_path: str, leading_seconds: float, trailing_seconds: float) -> None:
    """短い発話でもSTTが扱いやすいよう、WAVの前後へ無音を追加する。"""
    try:
        with wave.open(wav_path, "rb") as wav_file:
            params = wav_file.getparams()
            frames = wav_file.readframes(wav_file.getnframes())
        if params.comptype != "NONE":
            return
        frame_size = params.nchannels * params.sampwidth
        leading_frames = max(0, int(params.framerate * leading_seconds))
        trailing_frames = max(0, int(params.framerate * trailing_seconds))
        silence = b"\x00" * frame_size
        padded = silence * leading_frames + frames + silence * trailing_frames
        with wave.open(wav_path, "wb") as wav_file:
            wav_file.setparams(params)
            wav_file.writeframes(padded)
        log.debug("STT向けにWAVへ無音を追加しました: %s leading=%.2f trailing=%.2f", wav_path, leading_seconds, trailing_seconds)
    except (wave.Error, OSError) as exc:
        log.debug("WAV無音追加をスキップしました: %s: %s", wav_path, exc)


def _is_expected_arecord_interrupt(stderr: str) -> bool:
    """arecord を SIGINT 停止した時の既知 stderr か判定する。"""
    return "Aborted by signal Interrupt" in stderr or "Interrupted system call" in stderr


def _repair_wav_header(wav_path: str) -> None:
    """arecord停止時に残る不正なWAVフレーム数を実データ量に合わせて修復する。"""
    try:
        with wave.open(wav_path, "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_rate = wav_file.getframerate()
            declared_frames = wav_file.getnframes()
            raw = wav_file.readframes(declared_frames)
    except (wave.Error, OSError):
        return
    bytes_per_frame = channels * sample_width
    if bytes_per_frame <= 0:
        return
    actual_frames = len(raw) // bytes_per_frame
    if actual_frames == declared_frames:
        return
    tmp_path = f"{wav_path}.repair"
    with wave.open(tmp_path, "wb") as repaired:
        repaired.setnchannels(channels)
        repaired.setsampwidth(sample_width)
        repaired.setframerate(frame_rate)
        repaired.writeframes(raw[: actual_frames * bytes_per_frame])
    os.replace(tmp_path, wav_path)
    log.info("WAVヘッダを修復しました: declared=%s actual=%s", declared_frames, actual_frames)


def _write_pcm16_wav(path: Path, frames: list[bytes], sample_rate: int) -> None:
    """PCM16 monoフレームをWAVファイルへ書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"".join(frames))
