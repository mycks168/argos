"""1つの arecord の入力を、複数の処理へ配る共有マイク入力。"""

from __future__ import annotations

import contextlib
import logging
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Iterable

from argos.hardware.audio_device_selection import select_available_input_device
from argos.hardware.pcm16_resample import resample_pcm16

log = logging.getLogger(__name__)


ARECORD_STOP_TIMEOUT_SECONDS = 1


class AudioInputSubscription:
    """共有マイク入力から音声チャンクを受け取る購読ハンドル。"""

    def __init__(self, source: "AudioInputStream", subscriber_id: int, frames: "queue.Queue[bytes]") -> None:
        """購読元とキューを保持する。"""
        self._source = source
        self._subscriber_id = subscriber_id
        self._frames = frames
        self._closed = False

    def read(self, timeout: float = 1.0) -> bytes:
        """次のPCM16 monoチャンクを返す。タイムアウト時は空bytesを返す。"""
        if self._closed:
            return b""
        try:
            return self._frames.get(timeout=timeout)
        except queue.Empty:
            return b""

    def close(self) -> None:
        """購読を解除する。"""
        if self._closed:
            return
        self._closed = True
        self._source.unsubscribe(self._subscriber_id)


# 購読者ごとにためておける音声のかたまりの数（80ms なら約20秒分）。読み遅れた購読者の分だけ捨てる
SUBSCRIBER_QUEUE_CHUNKS = 256


class AudioInputStream:
    """1つのarecord入力を複数処理へ配信する共有マイクストリーム。"""

    def __init__(
        self,
        devices: str | Iterable[str],
        capture_sample_rate: int,
        output_sample_rate: int,
        *,
        chunk_ms: int = 80,
        stop_when_idle: bool = False,
    ) -> None:
        """入力デバイス候補と配信サンプルレートを保持する。

        stop_when_idle=True のときは、購読者がいなくなったらarecordを止める
        （ウェイクワードを使わず、PTTの録音中だけマイクを開く場合）。
        次に購読されたら、また開く。
        """
        self._devices = (devices,) if isinstance(devices, str) else tuple(devices)
        if not self._devices:
            raise ValueError("共有マイク入力デバイス候補が空です")
        self._device = self._devices[0]
        self._capture_sample_rate = max(1, int(capture_sample_rate))
        self._output_sample_rate = max(1, int(output_sample_rate))
        self._chunk_ms = max(10, int(chunk_ms))
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._subscribers: dict[int, queue.Queue[bytes]] = {}
        self._next_subscriber_id = 1
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop_when_idle = stop_when_idle
        # 開始と停止を同時に進めないためのロック。購読の追加・解除（_lock）とは分ける。
        self._lifecycle_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        """マイク入力を読み続けている（arecordを開いている、または開き直している）ならTrueを返す。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def output_sample_rate(self) -> int:
        """購読者へ配信するサンプルレートを返す。"""
        return self._output_sample_rate

    def start(self) -> None:
        """共有マイク入力を開始する。"""
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """共有マイク入力を停止する。"""
        with self._lifecycle_lock:
            self._halt()
        with self._lock:
            self._subscribers.clear()

    def _halt(self) -> None:
        """arecordと読み取りスレッドを止める（_lifecycle_lock を持って呼ぶ）。"""
        self._stop.set()
        self._stop_process()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)

    def subscribe(self) -> AudioInputSubscription:
        """音声チャンク購読を作成する。

        購読者を先に登録してから開始する。登録の前に開始すると、別の購読の解除で
        「購読者がいない」と判断されて、開始した直後に止められることがあるため。
        """
        frames: queue.Queue[bytes] = queue.Queue(maxsize=SUBSCRIBER_QUEUE_CHUNKS)
        with self._lock:
            subscriber_id = self._next_subscriber_id
            self._next_subscriber_id += 1
            self._subscribers[subscriber_id] = frames
        self.start()
        return AudioInputSubscription(self, subscriber_id, frames)

    def unsubscribe(self, subscriber_id: int) -> None:
        """指定購読者を解除する。stop_when_idle なら、最後の購読者が抜けたときにarecordを止める。"""
        with self._lock:
            self._subscribers.pop(subscriber_id, None)
        if self._stop_when_idle:
            self._stop_if_idle()

    def _stop_if_idle(self) -> None:
        """購読者がいなければarecordを止める。"""
        with self._lifecycle_lock:
            with self._lock:
                if self._subscribers:
                    return
            if not self.is_running:
                return
            log.info("共有マイク入力を使う処理がなくなったため、マイクを閉じます")
            self._halt()

    def _run(self) -> None:
        """arecord raw入力を読み、購読者へ配信し続ける。"""
        while not self._stop.is_set():
            try:
                self._run_process()
            except Exception:
                if self._stop.is_set():
                    # 止めたためにarecordが終わっただけなので、失敗として扱わない。
                    return
                log.exception("共有マイク入力が失敗しました。再試行します")
                if self._stop.wait(2.0):
                    return

    def _run_process(self) -> None:
        """arecordプロセスを開いて音声を配信する。"""
        proc = self._open_arecord()
        self._proc = proc
        chunk_size = max(1, int(self._capture_sample_rate * self._chunk_ms / 1000))
        bytes_per_chunk = chunk_size * 2
        try:
            while not self._stop.is_set():
                data = proc.stdout.read(bytes_per_chunk) if proc.stdout else b""
                if not data:
                    raise RuntimeError("共有マイク入力の音声ストリームが終了しました")
                model_data = resample_pcm16(data, self._capture_sample_rate, self._output_sample_rate)
                self._publish(model_data)
        finally:
            self._stop_process()

    def _open_arecord(self) -> subprocess.Popen[bytes]:
        """候補デバイスからarecord raw入力を開始する。"""
        self._device = select_available_input_device((self._device, *self._devices))
        cmd = [
            "arecord",
            "-D",
            self._device,
            "-f",
            "S16_LE",
            "-r",
            str(self._capture_sample_rate),
            "-c",
            "1",
            "-t",
            "raw",
            "-",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.1)
        if proc.poll() is None:
            log.info("共有マイク入力開始: %s", " ".join(cmd))
            return proc
        stderr = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
        raise RuntimeError(f"共有マイク入力デバイスを開けません: {stderr}")

    def _publish(self, data: bytes) -> None:
        """購読者キューへ音声を配信する。"""
        with self._lock:
            subscribers = tuple(self._subscribers.values())
        for frames in subscribers:
            if frames.full():
                with contextlib.suppress(queue.Empty):
                    frames.get_nowait()
            with contextlib.suppress(queue.Full):
                frames.put_nowait(data)

    def _stop_process(self) -> None:
        """arecordプロセスを停止する。"""
        proc = self._proc
        self._proc = None
        stop_arecord(proc)


def stop_arecord(proc: subprocess.Popen[bytes] | None) -> None:
    """arecord を SIGINT で止める。WAV の後始末をさせるため、まず SIGINT を送り、待っても終わらなければ kill する。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
        proc.wait(timeout=ARECORD_STOP_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        proc.wait(timeout=ARECORD_STOP_TIMEOUT_SECONDS)


