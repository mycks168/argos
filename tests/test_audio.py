import os
import threading
import wave
from io import BytesIO
from pathlib import Path

from argos.hardware.audio import AudioPlayer
from argos.hardware.audio_device_selection import select_available_input_device
from argos.hardware.audio_input_stream import AudioInputStream
from argos.hardware.pcm16_resample import resample_pcm16
from argos.hardware.recording import (
    Recorder,
    StreamRecorder,
    _pad_wav_silence,
    _repair_wav_header,
    cleanup_stale_recordings,
)


class FakeProc:
    def __init__(self):
        self.signals = []
        self.killed = False
        self.terminated = False
        self.stdin = self
        self.stderr = None
        self.returncode = 0
        self.wait_calls = 0
        self.input = b""

    def poll(self):
        return None

    def send_signal(self, signal):
        self.signals.append(signal)

    def wait(self, timeout=None):
        self.wait_calls += 1
        return 0

    def kill(self):
        self.killed = True

    def terminate(self):
        self.terminated = True

    def communicate(self, input=None, timeout=None):
        self.input = input
        return b"", b""

    def write(self, data):
        self.input += data
        return len(data)

    def flush(self):
        pass

    def close(self):
        pass


def _recording_path(command):
    """arecordコマンドから録音先WAVパスを取り出す。"""
    return command[-1]


def test_recorder_start_stop_cancel(monkeypatch, tmp_path):
    proc = FakeProc()
    calls = []
    wav_path = tmp_path / "u.wav"
    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(wav_path))
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: calls.append(command) or proc)

    recorder = Recorder("mic", 16000)
    recorder.start()
    assert recorder.is_recording
    assert calls[0][0] == "arecord"
    assert "-D" in calls[0]
    first_path = _recording_path(calls[0])
    assert first_path != str(wav_path)
    assert first_path.startswith(str(tmp_path))
    Path(first_path).write_bytes(b"RIFF" + b"0" * 200)
    assert recorder.stop() == first_path

    recorder.start()
    second_path = _recording_path(calls[1])
    Path(second_path).write_bytes(b"RIFF" + b"1" * 200)
    recorder.cancel()
    assert proc.killed
    assert not Path(second_path).exists()


def test_recorder_selects_available_device_on_start(monkeypatch, tmp_path):
    """録音開始時に接続済みカードの候補を選ぶ。"""
    proc = FakeProc()
    calls = []
    wav_path = tmp_path / "u.wav"
    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(wav_path))
    monkeypatch.setattr("argos.hardware.audio_device_selection._read_asound_cards", lambda: " 1 [H2]: USB-Audio - HyperX\n")
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: calls.append(command) or proc)
    recorder = Recorder(("plughw:CARD=Missing,DEV=0", "plughw:CARD=H2,DEV=0"), 16000)

    recorder.start()

    assert calls[0][calls[0].index("-D") + 1] == "plughw:CARD=H2,DEV=0"


def test_recorder_reuses_detected_fallback_device(monkeypatch, tmp_path):
    """一度検出したフォールバック先は次回録音で優先する。"""
    proc = FakeProc()
    calls = []
    scan_count = 0
    wav_path = tmp_path / "u.wav"

    def list_capture_devices():
        nonlocal scan_count
        scan_count += 1
        return ("plughw:CARD=Microphone,DEV=0",)

    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(wav_path))
    monkeypatch.setattr("argos.hardware.audio_device_selection._read_asound_cards", lambda: " 2 [Microphone]: USB-Audio - USB Microphone\n")
    monkeypatch.setattr("argos.hardware.audio_device_selection._list_capture_devices", list_capture_devices)
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: calls.append(command) or proc)
    recorder = Recorder(("plughw:CARD=Missing,DEV=0",), 16000)

    recorder.start()
    recorder.cancel()
    recorder.start()

    assert calls[0][calls[0].index("-D") + 1] == "plughw:CARD=Microphone,DEV=0"
    assert calls[1][calls[1].index("-D") + 1] == "plughw:CARD=Microphone,DEV=0"
    assert scan_count == 1


def test_stream_recorder_writes_shared_input_to_wav(monkeypatch, tmp_path):
    """共有マイク入力からPTT録音用WAVを作成する。"""
    wav_path = tmp_path / "utterance.wav"
    frames = [b"\x00\x40" * 160, b"\x00\xc0" * 160]

    class FakeSubscription:
        def __init__(self):
            self.closed = False

        def read(self, timeout=1.0):
            return frames.pop(0) if frames else b""

        def close(self):
            self.closed = True

    class FakeSource:
        def __init__(self):
            self.subscription = FakeSubscription()

        def subscribe(self):
            return self.subscription

    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(wav_path))
    recorder = StreamRecorder(FakeSource(), 16000)

    recorder.start()
    import time

    time.sleep(0.05)
    written = recorder.stop()

    assert written.startswith(str(tmp_path))
    with wave.open(written, "rb") as wav_file:
        assert wav_file.getframerate() == 16000
        assert wav_file.getnframes() > 320


def test_audio_input_stream_resamples_before_publish(monkeypatch):
    """共有マイク入力は購読者へ配信する前に指定レートへ変換する。"""
    stream = AudioInputStream("mic", 48000, 16000)
    monkeypatch.setattr(stream, "start", lambda: None)
    subscription = stream.subscribe()
    data = b"".join(int(value).to_bytes(2, "little", signed=True) for value in (0, 3, 6, 9, 12, 15))

    stream._publish(resample_pcm16(data, 48000, 16000))

    assert subscription.read(timeout=0.01) == b"\x03\x00\x0c\x00"
    subscription.close()


def test_select_available_input_device_falls_back_to_first(monkeypatch):
    """候補が見つからない場合は先頭候補を返す。"""
    monkeypatch.setattr("argos.hardware.audio_device_selection._read_asound_cards", lambda: " 1 [H2]: USB-Audio - HyperX\n")
    monkeypatch.setattr("argos.hardware.audio_device_selection._list_capture_devices", lambda: ())

    assert select_available_input_device(("plughw:CARD=Missing,DEV=0", "plughw:CARD=Other,DEV=0")) == "plughw:CARD=Missing,DEV=0"


def test_select_available_input_device_uses_detected_capture_device(monkeypatch):
    """設定候補が外れている場合は検出した録音デバイスへフォールバックする。"""
    monkeypatch.setattr("argos.hardware.audio_device_selection._read_asound_cards", lambda: " 2 [Microphone]: USB-Audio - USB Microphone\n")
    monkeypatch.setattr("argos.hardware.audio_device_selection._list_capture_devices", lambda: ("plughw:CARD=Microphone,DEV=0",))

    assert select_available_input_device(("plughw:CARD=Missing,DEV=0",)) == "plughw:CARD=Microphone,DEV=0"


def test_select_available_input_device_matches_padded_card_name(monkeypatch):
    """ALSAカード名の右側空白を無視して候補を選ぶ。"""
    monkeypatch.setattr(
        "argos.hardware.audio_device_selection._read_asound_cards",
        lambda: " 2 [Microphone     ]: USB-Audio - USB Microphone\n",
    )
    monkeypatch.setattr("argos.hardware.audio_device_selection._list_capture_devices", lambda: ())

    assert select_available_input_device(("plughw:CARD=Microphone,DEV=0",)) == "plughw:CARD=Microphone,DEV=0"


def test_recorder_stop_raises_when_file_missing(monkeypatch, tmp_path):
    proc = FakeProc()
    proc.returncode = 1
    proc.stderr = None
    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(tmp_path / "missing.wav"))
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: proc)
    recorder = Recorder("bad-device", 16000)

    recorder.start()
    try:
        recorder.stop()
    except RuntimeError as exc:
        assert "録音ファイルが作成されませんでした" in str(exc)
    else:
        raise AssertionError("RuntimeError が発生しませんでした")


def test_recorder_stop_accepts_arecord_sigint_message(monkeypatch, tmp_path):
    proc = FakeProc()
    proc.returncode = 1

    class FakeStderr:
        def read(self):
            return b"Aborted by signal Interrupt...\narecord: pcm_read:2272: read error: Interrupted system call"

    proc.stderr = FakeStderr()
    calls = []
    wav_path = tmp_path / "u.wav"
    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(wav_path))
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: calls.append(command) or proc)
    recorder = Recorder("mic", 16000)

    recorder.start()
    written_path = _recording_path(calls[0])
    Path(written_path).write_bytes(b"RIFF" + b"0" * 200)

    assert recorder.stop() == written_path


def test_cleanup_stale_recordings_removes_old_temp_files(monkeypatch, tmp_path):
    """起動時掃除で古い録音一時ファイルだけ削除する。"""
    base_path = tmp_path / "utterance.wav"
    stale_path = tmp_path / "utterance-old.wav"
    fresh_path = tmp_path / "utterance-fresh.wav"
    other_path = tmp_path / "other.wav"
    stale_path.write_bytes(b"old")
    fresh_path.write_bytes(b"fresh")
    other_path.write_bytes(b"other")
    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(base_path))
    monkeypatch.setattr("argos.hardware.recording.time.time", lambda: 10_000)
    old_mtime = 10_000 - 7200
    fresh_mtime = 10_000 - 30
    os.utime(stale_path, (old_mtime, old_mtime))
    os.utime(fresh_path, (fresh_mtime, fresh_mtime))
    os.utime(other_path, (old_mtime, old_mtime))

    assert cleanup_stale_recordings(max_age_seconds=3600) == 1
    assert not stale_path.exists()
    assert fresh_path.exists()
    assert other_path.exists()


def test_repair_wav_header_fixes_arecord_interrupted_size(tmp_path):
    """arecordの中断で残る過大なWAVフレーム数を修復する。"""
    wav_path = tmp_path / "broken.wav"
    with wave.open(str(wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes((1000).to_bytes(2, "little", signed=True) * 1600)
    with wav_path.open("r+b") as wav_file:
        wav_file.seek(4)
        wav_file.write((0x7FFFFFFF).to_bytes(4, "little"))
        wav_file.seek(40)
        wav_file.write((0x7FFFFFFF).to_bytes(4, "little"))

    with wave.open(str(wav_path), "rb") as wav_file:
        assert wav_file.getnframes() > 1_000_000

    _repair_wav_header(str(wav_path))

    with wave.open(str(wav_path), "rb") as wav_file:
        assert wav_file.getnframes() == 1600


def test_pad_wav_silence_adds_leading_and_trailing_frames(tmp_path):
    """短い発話向けの前後無音追加でWAVフレーム数が増える。"""
    wav_path = tmp_path / "short.wav"
    with wave.open(str(wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes((1000).to_bytes(2, "little", signed=True) * 1600)

    _pad_wav_silence(str(wav_path), leading_seconds=0.1, trailing_seconds=0.2)

    with wave.open(str(wav_path), "rb") as wav_file:
        assert wav_file.getnframes() == 1600 + 1600 + 3200


def test_audio_player_play_and_cancel(monkeypatch):
    proc = FakeProc()
    popen_calls = []
    run_calls = []
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: popen_calls.append(command) or proc)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: run_calls.append(command))

    player = AudioPlayer("speaker", "card0", 80)
    player.play_wav(b"wav")
    player._proc = proc
    player.cancel()

    assert run_calls
    assert popen_calls[0] == ["aplay", "-q", "-D", "speaker", "-"]
    assert proc.input == b"wav"
    assert proc.terminated
    assert proc.wait_calls >= 1


def test_audio_player_set_volume_applies_amixer(monkeypatch):
    """音量変更時は0から100へ丸めてALSAへ反映する。"""
    run_calls = []
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: run_calls.append(command))

    player = AudioPlayer("speaker", "card0", 80)

    assert player.set_volume(120) == 100
    assert player.volume == 100
    assert run_calls[0] == ["amixer", "-q", "-D", "hw:CARD=card0", "set", "Master", "100%"]


def test_audio_player_set_volume_skips_amixer_without_card(monkeypatch):
    """出力カード未指定時はHWミキサーを触らず、WAVスケールのみで音量調整する。

    ec_sink など PipeWire 仮想シンク経由の再生で amixer がデフォルトデバイスの
    音量を触ると、WAVスケールと二重に効いて音量が一貫しなくなるため。
    """
    run_calls = []
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: run_calls.append(command))

    player = AudioPlayer("plughw:0,0", "", 80)

    assert player.set_volume(35) == 35
    assert player.volume == 35
    assert run_calls == []  # amixer は一切呼ばれない


def test_audio_player_clamps_initial_volume_out_of_range():
    """保存済み設定に範囲外値が入っていても初期化時に0-100へ丸める。"""
    assert AudioPlayer("plughw:0,0", "", 180).volume == 100
    assert AudioPlayer("plughw:0,0", "", -20).volume == 0
    assert AudioPlayer("plughw:0,0", "", 60).volume == 60


def test_audio_player_scales_wav_before_playback(monkeypatch):
    """plughw直指定でも効くように再生PCMへソフトウェア音量を掛ける。"""
    proc = FakeProc()
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: proc)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    with BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes((10000).to_bytes(2, "little", signed=True))
        wav_data = buffer.getvalue()

    player = AudioPlayer("plughw:0,0", "", 25)
    player.play_wav(wav_data)

    sample = int.from_bytes(proc.input[:2], "little", signed=True)
    assert sample == 2500


class HoldProc(FakeProc):
    """pidを持ち、終了状態を切り替えられる再生プロセスの代役。"""

    pid = 4321


def _play_pcm_wav(frames=4096):
    """16bit PCMの短いWAVを作る。"""
    buffer = BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(b"\x01\x00" * frames)
    return buffer.getvalue()


def test_audio_player_hold_and_release_signal_running_aplay(monkeypatch):
    """保留で再生中のaplayを一時停止し、再開で続きを再生する。"""
    import signal as signal_module

    sent = []
    monkeypatch.setattr("argos.hardware.audio.os.kill", lambda pid, sig: sent.append((pid, sig)))
    player = AudioPlayer("speaker", "", 80)
    player._proc = HoldProc()

    player.hold()
    assert player.is_held
    player.hold()
    player.release()

    assert not player.is_held
    assert sent == [(4321, signal_module.SIGSTOP), (4321, signal_module.SIGCONT)]


def test_audio_player_hold_timer_forces_release_after_limit(monkeypatch):
    """保留が上限を超えたら自動で再開する（他アプリが鳴らし続けても発話が止まりきらない）。"""
    timers = []

    class FakeTimer:
        """タイマーの設定を記録する。"""

        def __init__(self, interval, callback):
            """間隔とコールバックを保存する。"""
            self.interval, self.callback, self.cancelled, self.daemon = interval, callback, False, False
            timers.append(self)

        def start(self):
            """開始は記録しない。"""

        def cancel(self):
            """取り消しを記録する。"""
            self.cancelled = True

    monkeypatch.setattr("argos.hardware.audio.threading.Timer", FakeTimer)
    player = AudioPlayer("speaker", "", 80)
    player.set_max_hold_seconds(0)
    assert player._max_hold_seconds == 1.0
    player.set_max_hold_seconds(20)

    player.hold()
    assert timers[0].interval == 20.0 and player.is_held
    timers[0].callback()
    assert not player.is_held

    player.hold()
    player.release()
    assert timers[1].cancelled


def test_audio_player_release_without_hold_is_safe(monkeypatch):
    """保留していなくても、再開は何もせず安全に終わる。"""
    sent = []
    monkeypatch.setattr("argos.hardware.audio.os.kill", lambda pid, sig: sent.append(sig))
    player = AudioPlayer("speaker", "", 80)
    player.release()
    assert not player.is_held and sent == []


def test_audio_player_signal_ignores_finished_or_missing_process(monkeypatch):
    """終了済みのプロセスや、pidを持たない代役には、シグナルを送らない。"""
    sent = []
    monkeypatch.setattr("argos.hardware.audio.os.kill", lambda pid, sig: sent.append(sig))
    player = AudioPlayer("speaker", "", 80)
    finished = HoldProc()
    finished.poll = lambda: 0
    player._proc = finished
    player.hold()
    player.release()
    player._proc = FakeProc()
    player.hold()
    player.release()
    assert sent == []


def test_audio_player_streaming_waits_while_held(monkeypatch):
    """保留中は次の音声を始めず、再開されたら続きを再生する。"""
    import threading
    import time

    proc = FakeProc()
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: proc)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    player = AudioPlayer("speaker", "", 100)
    player.hold()
    finished = threading.Event()

    def speak():
        """保留中に発話を始める。"""
        player.play_wav(_play_pcm_wav())
        finished.set()

    thread = threading.Thread(target=speak, daemon=True)
    thread.start()
    time.sleep(0.2)
    assert not finished.is_set() and proc.input == b""

    player.release()
    assert finished.wait(2)
    assert len(proc.input) == 4096 * 2


def test_audio_player_cancel_resumes_stopped_process_before_terminate(monkeypatch):
    """一時停止中のプロセスは、先に再開させてから終了させる（SIGTERMを受け取れないため）。"""
    import signal as signal_module

    order = []
    monkeypatch.setattr("argos.hardware.audio.os.kill", lambda pid, sig: order.append(("kill", sig)))
    proc = HoldProc()
    proc.terminate = lambda: order.append(("terminate", None))
    player = AudioPlayer("speaker", "", 80)
    player._proc = proc

    player.cancel()

    assert order == [("kill", signal_module.SIGCONT), ("terminate", None)]


class BlockingProc(FakeProc):
    """communicateが、外から許可するまで終わらない再生プロセスの代役。"""

    def __init__(self, gate):
        """再生の終了を制御するイベントを受け取る。"""
        super().__init__()
        self.gate = gate

    def communicate(self, input=None, timeout=None):
        """許可があるまで、再生中のまま待つ。"""
        self.input = input
        self.gate.wait(5)
        return b"", b""


def test_audio_player_plays_one_voice_at_a_time(monkeypatch):
    """同時に再生しようとしても、声が混ざらないよう、順番に再生する。"""
    import threading
    import time

    started = []
    gates = [threading.Event(), threading.Event()]
    procs = [BlockingProc(gates[0]), BlockingProc(gates[1])]

    def popen(command, **kwargs):
        """起動された順に、用意したプロセスを返す。"""
        started.append(time.monotonic())
        return procs[len(started) - 1]

    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", popen)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    player = AudioPlayer("speaker", "", 100)
    first = threading.Thread(target=player.play_wav, args=(b"one",), daemon=True)
    second = threading.Thread(target=player.play_wav, args=(b"two",), daemon=True)

    first.start()
    while not started:
        time.sleep(0.01)
    second.start()
    time.sleep(0.3)
    assert len(started) == 1

    gates[0].set()
    first.join(2)
    while len(started) < 2:
        time.sleep(0.01)
    gates[1].set()
    second.join(2)
    assert procs[0].input == b"one" and procs[1].input == b"two"


def test_audio_player_drops_waiting_playback_after_cancel(monkeypatch):
    """順番待ちの間にcancel()されたら、その音声は再生しない。中断後の新しい再生は通常どおり鳴る。"""
    import threading
    import time

    gate = threading.Event()
    played = []
    procs = [BlockingProc(gate)]

    def popen(command, **kwargs):
        """1回目は待たせ、以降は普通の代役を返す。"""
        proc = procs[0] if not played else FakeProc()
        played.append(proc)
        return proc

    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", popen)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    player = AudioPlayer("speaker", "", 100)
    first = threading.Thread(target=player.play_wav, args=(b"one",), daemon=True)
    waiting = threading.Thread(target=player.play_wav, args=(b"waiting",), daemon=True)
    first.start()
    while not played:
        time.sleep(0.01)
    waiting.start()
    time.sleep(0.2)

    player.cancel()
    gate.set()
    first.join(2)
    waiting.join(2)
    assert len(played) == 1

    player.play_wav(b"after")
    assert len(played) == 2 and played[1].input == b"after"


def test_audio_player_cancel_when_idle_does_not_block_next_playback(monkeypatch):
    """何も再生していないときのcancel()のあとも、次の再生は、そのまま鳴る。"""
    procs = []
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: procs.append(FakeProc()) or procs[-1])
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    player = AudioPlayer("speaker", "", 100)
    player.cancel()
    player.cancel()
    player.play_wav(b"voice")
    assert len(procs) == 1 and procs[0].input == b"voice"


def test_audio_player_play_wav_reports_completion(monkeypatch):
    """最後まで再生できたらTrue、順番待ちの間や再生中に中断されたらFalseを返す。"""
    proc = FakeProc()
    monkeypatch.setattr("argos.hardware.audio.subprocess.Popen", lambda command, **kwargs: proc)
    monkeypatch.setattr("argos.hardware.audio.subprocess.run", lambda command, **kwargs: None)
    player = AudioPlayer("speaker", "", 100)
    assert player.play_wav(b"voice") is True

    # 再生の途中でcancel()された（世代が進んだ）場合。
    original = proc.communicate

    def cancel_while_playing(input=None, timeout=None):
        """再生中に、利用者の発話などで中断された状態を作る。"""
        player.cancel()
        return original(input=input, timeout=timeout)

    proc.communicate = cancel_while_playing
    assert player.play_wav(b"voice") is False
    proc.communicate = original
    assert player.play_wav(b"voice") is True


def test_stream_recorder_passes_chunks_to_on_audio(monkeypatch, tmp_path):
    """録りながら、音声チャンクを on_audio へ順に渡す。失敗しても録音は続ける。"""
    frames = [b"\x00\x40" * 160, b"\x00\xc0" * 160]
    received = []

    class FakeSubscription:
        def read(self, timeout=1.0):
            return frames.pop(0) if frames else b""

        def close(self):
            pass

    class FakeSource:
        def subscribe(self):
            return FakeSubscription()

    def on_audio(data):
        received.append(data)
        if len(received) == 1:
            raise RuntimeError("送信先の失敗")

    monkeypatch.setattr("argos.hardware.recording.WAV_PATH", str(tmp_path / "utterance.wav"))
    recorder = StreamRecorder(FakeSource(), 16000)

    recorder.start(on_audio=on_audio)
    import time

    time.sleep(0.05)
    written = recorder.stop()

    assert received == [b"\x00\x40" * 160, b"\x00\xc0" * 160]
    with wave.open(written, "rb") as wav_file:
        assert wav_file.getnframes() > 320


class _EndlessArecord:
    """止められるまで無音を返し続ける arecord の偽物。"""

    def __init__(self, opened):
        self.stopped = threading.Event()
        self.stdout = self
        opened.append(self)

    def read(self, size):
        if self.stopped.wait(0.01):
            return b""
        return b"\x00" * size

    def poll(self):
        return 0 if self.stopped.is_set() else None

    def send_signal(self, _signum):
        self.stopped.set()

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.stopped.set()


def _stream_with_fake_arecord(monkeypatch, **kwargs):
    """偽の arecord を開く共有マイク入力を作る。"""
    opened = []
    stream = AudioInputStream("mic", 16000, 16000, **kwargs)
    monkeypatch.setattr(stream, "_open_arecord", lambda: _EndlessArecord(opened))
    return stream, opened


def test_audio_input_stream_stops_when_idle(monkeypatch, caplog):
    """stop_when_idle なら、最後の購読者が抜けたらマイクを閉じ、次の購読で開き直す。"""
    stream, opened = _stream_with_fake_arecord(monkeypatch, stop_when_idle=True)

    first = stream.subscribe()
    second = stream.subscribe()
    assert first.read(timeout=1.0)
    first.close()
    assert stream.is_running
    assert not opened[0].stopped.is_set()

    with caplog.at_level("ERROR"):
        second.close()
    assert not stream.is_running
    assert opened[0].stopped.is_set()
    assert "失敗" not in caplog.text

    again = stream.subscribe()
    assert again.read(timeout=1.0)
    assert len(opened) == 2
    again.close()
    assert not stream.is_running


def test_audio_input_stream_keeps_running_by_default(monkeypatch):
    """既定（ウェイクワードあり）では、購読者がいなくなってもマイクを開いたままにする。"""
    stream, opened = _stream_with_fake_arecord(monkeypatch)

    subscription = stream.subscribe()
    assert subscription.read(timeout=1.0)
    subscription.close()

    assert stream.is_running
    stream.stop()
    assert not stream.is_running
    assert opened[0].stopped.is_set()


def test_audio_input_stream_idle_stop_skips_when_not_running(monkeypatch):
    """動いていないときに購読を解除しても何もしない。"""
    stream, opened = _stream_with_fake_arecord(monkeypatch, stop_when_idle=True)
    monkeypatch.setattr(stream, "start", lambda: None)

    stream.subscribe().close()

    assert opened == []
