"""ALSA を使った録音と音声再生。"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import signal
import struct
import subprocess
import threading
import wave

from argos.hardware.pcm16_wav import read_pcm16_wav

log = logging.getLogger(__name__)

# 再生中の音量変更を反映する単位。小さいほど反映が早く、大きいほど書き込みの回数が減る。
STREAMING_CHUNK_FRAMES = 2048


class AudioPlayer:
    """aplay に WAV バイト列を渡して再生する。"""

    def __init__(self, output_device: str, output_card: str, volume: int) -> None:
        """出力先デバイスと音量設定を保持する。"""
        self._output_device = output_device
        self._output_card = output_card
        # 保存済み設定に範囲外値(例: 過去のゴミで180)が入っていても爆音にならないよう丸める。
        self._volume = max(0, min(100, int(volume)))
        self._volume_lock = threading.Lock()
        self._volume_set = False
        self._proc: subprocess.Popen[bytes] | None = None
        # 他アプリの音声(ナビ案内など)を優先するための保留。Eventがセット中は再生してよい。
        self._playable = threading.Event()
        self._playable.set()
        self._hold_lock = threading.Lock()
        self._hold_timer: threading.Timer | None = None
        self._max_hold_seconds = 20.0
        # 複数のスレッド（応答・状態案内・通知）が同時に再生しようとしても、声が混ざらないよう順番に再生する。
        # cancel()のたびに世代を進め、順番待ちの間に中断された再生は、鳴らさずに捨てる。
        self._play_lock = threading.Lock()
        self._cancel_epoch = 0

    @property
    def volume(self) -> int:
        """現在の再生音量を返す。"""
        with self._volume_lock:
            return self._volume

    @property
    def is_playing(self) -> bool:
        """現在再生プロセスが動いている場合はTrueを返す。"""
        proc = self._proc
        return proc is not None and proc.poll() is None

    def set_volume(self, volume: int) -> int:
        """再生音量を0から100の範囲に丸めて反映し、反映後の値を返す。"""
        with self._volume_lock:
            self._volume = max(0, min(100, int(volume)))
            applied = self._volume
        self._apply_volume()
        self._volume_set = True
        return applied

    @property
    def is_held(self) -> bool:
        """他アプリの音声を優先して、再生を保留中ならTrueを返す。"""
        return not self._playable.is_set()

    def set_max_hold_seconds(self, seconds: float) -> None:
        """保留の上限秒数を設定する。上限を過ぎたら、他アプリの再生中でも再開する。"""
        self._max_hold_seconds = max(1.0, float(seconds))

    def hold(self) -> None:
        """再生を保留する。再生中の aplay は一時停止し、次の音声は再開まで始めない。

        他アプリが鳴らし続けても発話が永久に止まらないよう、上限秒数で自動的に再開する。
        """
        with self._hold_lock:
            if not self._playable.is_set():
                return
            self._playable.clear()
            self._signal_proc(signal.SIGSTOP)
            timer = threading.Timer(self._max_hold_seconds, self._release_after_limit)
            timer.daemon = True
            self._hold_timer = timer
            timer.start()

    def release(self) -> None:
        """保留を解除し、一時停止していた再生を続ける。"""
        with self._hold_lock:
            timer, self._hold_timer = self._hold_timer, None
            if timer is not None:
                timer.cancel()
            self._playable.set()
            self._signal_proc(signal.SIGCONT)

    def _release_after_limit(self) -> None:
        """保留が上限秒数を超えたときに、発話を再開する。"""
        log.warning("音声の保留が上限(%.0f秒)を超えたため、再開します", self._max_hold_seconds)
        self.release()

    def _signal_proc(self, sig: int) -> None:
        """再生中の aplay があればシグナルを送る。終了済みなら何もしない。"""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(OSError, AttributeError):
            os.kill(proc.pid, sig)

    def _wait_until_playable(self) -> None:
        """保留中なら再開まで待つ。上限はhold()のタイマーが保証する。"""
        self._playable.wait()

    def play_wav(self, wav_data: bytes) -> bool:
        """WAV データを同期的に再生し、最後まで再生できたらTrueを返す。

        すでに別の音声を再生中なら、終わるまで待ってから再生する（声を重ねない）。
        順番待ちの間、または再生中にcancel()が呼ばれたら、再生せず（または途中で止まり）、
        Falseを返す。
        """
        epoch = self._cancel_epoch
        with self._play_lock:
            if epoch != self._cancel_epoch:
                log.info("順番待ちの間に中断されたため、音声を再生しません")
                return False
            self._play_wav_locked(wav_data)
            return epoch == self._cancel_epoch

    def _play_wav_locked(self, wav_data: bytes) -> None:
        """再生の順番を得たあとの、実際の再生処理。"""
        self._wait_until_playable()
        self._set_volume_once()
        if self._play_wav_streaming(wav_data):
            return
        wav_data = self._scale_wav_volume(wav_data)
        proc = subprocess.Popen(
            ["aplay", "-q", "-D", self._output_device, "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._proc = proc
        try:
            proc.communicate(input=wav_data, timeout=120)
        finally:
            self._proc = None

    def cancel(self) -> None:
        """再生中の aplay を停止し、順番待ちの再生も取り消す。"""
        self._cancel_epoch += 1
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        # 一時停止中のプロセスはSIGTERMを受け取れないため、先に再開させる。
        self._signal_proc(signal.SIGCONT)
        proc.terminate()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1)
        finally:
            self._proc = None

    def _set_volume_once(self) -> None:
        """amixer で音量を一度だけ設定する。"""
        if self._volume_set:
            return
        self._apply_volume()
        self._volume_set = True

    def _apply_volume(self) -> None:
        """amixer で現在の音量を出力カードへ反映する。

        AUDIO_OUTPUT_CARD 未設定時はHWミキサーを操作せず、WAVスケール
        (_scale_wav_volume) のみで音量調整する。PipeWire仮想シンク(ec_sink)経由の
        再生では amixer がデフォルトデバイスの音量を触ると WAVスケールと二重に効いて
        しまうため、出力カードが明示された環境でのみHWミキサーを使う。
        """
        if not self._output_card:
            return
        volume = f"{self.volume}%"
        device_args = ["-D", f"hw:CARD={self._output_card}"]
        for control in ("Master", "PCM", "Headphone", "Speaker"):
            subprocess.run(
                ["amixer", "-q", *device_args, "set", control, volume],
                capture_output=True,
                check=False,
            )

    def _play_wav_streaming(self, wav_data: bytes) -> bool:
        """16bit PCM WAVを小分けにして、再生中の音量変更を反映する。"""
        wav = read_pcm16_wav(wav_data)
        if wav is None:
            return False
        proc = subprocess.Popen(
            [
                "aplay",
                "-q",
                "-D",
                self._output_device,
                "-t",
                "raw",
                "-f",
                "S16_LE",
                "-r",
                str(wav.framerate),
                "-c",
                str(wav.nchannels),
                "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._proc = proc
        try:
            if proc.stdin is None:
                return False
            previous_volume = self.volume
            for frames in wav.chunks(STREAMING_CHUNK_FRAMES):
                self._wait_until_playable()
                current_volume = self.volume
                proc.stdin.write(self._scale_pcm16_ramp(frames, previous_volume, current_volume, wav.nchannels))
                previous_volume = current_volume
            proc.stdin.close()
            proc.wait(timeout=120)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=1)
        finally:
            self._proc = None
        return True

    def _scale_wav_volume(self, wav_data: bytes) -> bytes:
        """16bit PCM WAVのサンプルへソフトウェア音量を反映する。"""
        volume = self.volume
        if volume == 100:
            return wav_data
        try:
            with wave.open(io.BytesIO(wav_data), "rb") as source:
                params = source.getparams()
                if params.sampwidth != 2:
                    return wav_data
                frames = source.readframes(params.nframes)
        except (wave.Error, EOFError):
            return wav_data
        scaled = self._scale_pcm16(frames, volume)
        with io.BytesIO() as buffer:
            with wave.open(buffer, "wb") as target:
                target.setparams(params)
                target.writeframes(scaled)
            return buffer.getvalue()

    def _scale_pcm16(self, frames: bytes, volume: int) -> bytes:
        """16bit little-endian PCMフレームへ指定音量を掛ける。"""
        volume = max(0, min(100, int(volume)))
        if volume == 100:
            return frames
        factor = volume / 100
        sample_count = len(frames) // 2
        samples = struct.unpack(f"<{sample_count}h", frames[: sample_count * 2])
        scaled = bytearray()
        for sample in samples:
            value = max(-32768, min(32767, int(sample * factor)))
            scaled.extend(struct.pack("<h", value))
        scaled.extend(frames[sample_count * 2 :])
        return bytes(scaled)

    def _scale_pcm16_ramp(self, frames: bytes, start_volume: int, end_volume: int, channels: int) -> bytes:
        """16bit PCMフレームへ音量を滑らかに掛ける。"""
        start_volume = max(0, min(100, int(start_volume)))
        end_volume = max(0, min(100, int(end_volume)))
        if start_volume == end_volume:
            return self._scale_pcm16(frames, end_volume)
        sample_count = len(frames) // 2
        frame_count = max(1, sample_count // max(1, channels))
        samples = struct.unpack(f"<{sample_count}h", frames[: sample_count * 2])
        scaled = bytearray()
        for index, sample in enumerate(samples):
            frame_index = min(frame_count - 1, index // max(1, channels))
            progress = frame_index / max(1, frame_count - 1)
            volume = start_volume + (end_volume - start_volume) * progress
            value = max(-32768, min(32767, int(sample * volume / 100)))
            scaled.extend(struct.pack("<h", value))
        scaled.extend(frames[sample_count * 2 :])
        return bytes(scaled)
