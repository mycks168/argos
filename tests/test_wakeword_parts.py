"""ウェイクワードの待ち受けから切り出した部品（入力・録音・スコアの記録・PCM の変換）のテスト。"""

from __future__ import annotations

import threading
import wave
from pathlib import Path

import numpy as np
import pytest

from argos.services.wakeword import input_stream, model, score_log, utterance_recorder
from argos.services.wakeword.input_stream import (
    ArecordWakeWordInputStream,
    SharedWakeWordInputStream,
    WakeWordInputStream,
    open_arecord,
)
from argos.services.wakeword.listener_settings import (
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
)
from argos.services.wakeword.pcm16_frames import (
    pcm16_frames_to_float,
    pcm16_rms,
    pcm16_samples,
)
from argos.services.wakeword.utterance_recorder import UtteranceRecorder

LOUD_CHUNK = (1000).to_bytes(2, "little", signed=True) * 160
QUIET_CHUNK = b"\x00\x00" * 160


class _Subscription:
    """読んだ回数と閉じたかを覚える共有入力の購読。"""

    def __init__(self) -> None:
        """記録を空にする。"""
        self.timeouts: list[float] = []
        self.is_closed = False

    def read(self, timeout: float) -> bytes:
        """待ち時間を記録して固定の音を返す。"""
        self.timeouts.append(timeout)
        return LOUD_CHUNK

    def close(self) -> None:
        """閉じたことを記録する。"""
        self.is_closed = True


class _Proc:
    """arecord の代わり。stdout と終了状態だけを持つ。"""

    def __init__(self, data: bytes = b"", returncode: int | None = None, stderr: bytes = b"") -> None:
        """読ませる音と終了状態を受け取る。"""
        self.stdout = _Pipe(data)
        self.stderr = _Pipe(stderr)
        self.returncode = returncode

    def poll(self) -> int | None:
        """終了状態を返す。"""
        return self.returncode


class _Pipe:
    """決まったバイト列を返すパイプ。"""

    def __init__(self, data: bytes) -> None:
        """返すバイト列を受け取る。"""
        self._data = data

    def read(self, size: int = -1) -> bytes:
        """先頭から size バイトを返す。"""
        chunk = self._data if size < 0 else self._data[:size]
        self._data = self._data[len(chunk) :]
        return chunk


def test_base_input_stream_requires_subclass() -> None:
    """共通の形は、そのままでは読めも閉じもしない。"""
    stream = WakeWordInputStream()
    with pytest.raises(NotImplementedError):
        stream.read()
    with pytest.raises(NotImplementedError):
        stream.close()


def test_shared_input_stream_reads_with_short_timeout_and_closes() -> None:
    """共有入力は短い待ち時間で読み、閉じると購読を解く。"""
    subscription = _Subscription()
    stream = SharedWakeWordInputStream(subscription)
    assert stream.read() == LOUD_CHUNK
    stream.close()
    assert subscription.timeouts == [input_stream.SHARED_READ_TIMEOUT_SECONDS]
    assert subscription.is_closed


def test_arecord_input_stream_resamples_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    """arecord から読んだ音は 16kHz に直し、閉じると arecord を止める。"""
    stopped: list[object] = []
    monkeypatch.setattr(input_stream, "stop_arecord", stopped.append)
    proc = _Proc(LOUD_CHUNK)
    stream = ArecordWakeWordInputStream(proc, len(LOUD_CHUNK), 16000)
    assert stream.read() == LOUD_CHUNK
    with pytest.raises(RuntimeError):
        stream.read()
    stream.close()
    assert stopped == [proc]


def test_open_arecord_tries_devices_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """開けない機器は飛ばし、最初に動き続けた機器の arecord を返す。"""
    running = _Proc()
    procs = iter([OSError("no device"), _Proc(returncode=1, stderr=b"busy"), running])

    def _popen(cmd: list[str], **_: object) -> _Proc:
        """用意した結果を順に返す。"""
        result = next(procs)
        if isinstance(result, OSError):
            raise result
        return result

    monkeypatch.setattr(input_stream.subprocess, "Popen", _popen)
    monkeypatch.setattr(input_stream.time, "sleep", lambda _seconds: None)
    assert open_arecord(["a", "b", "c"], 16000) is running


def test_open_arecord_reports_last_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """どの機器も開けなければ、最後の理由を添えて例外にする。"""
    monkeypatch.setattr(input_stream.subprocess, "Popen", lambda *_args, **_kwargs: _Proc(returncode=1, stderr=b"busy"))
    monkeypatch.setattr(input_stream.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError, match="busy"):
        open_arecord(["a"], 16000)


def test_open_arecord_without_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    """stderr が取れない arecord でも、理由なしの例外にする。"""
    proc = _Proc(returncode=1)
    proc.stderr = None
    monkeypatch.setattr(input_stream.subprocess, "Popen", lambda *_args, **_kwargs: proc)
    monkeypatch.setattr(input_stream.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError, match="開けません: $"):
        open_arecord(["a"], 16000)


def test_score_log_appends_lines(tmp_path: Path) -> None:
    """スコアは1行ずつ追記する。"""
    path = tmp_path / "nested" / "score.log"
    score_log.append_score_log(path, 0.4, 0.5, detected=False)
    score_log.append_score_log(path, 0.7, 0.5, detected=True)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("score=0.4000 threshold=0.5000 detected=0")
    assert lines[1].endswith("detected=1")


def test_score_log_ignores_write_errors(tmp_path: Path) -> None:
    """書けない場所でも例外にしない。"""
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    score_log.append_score_log(blocker / "score.log", 0.4, 0.5, detected=False)


def test_pcm16_conversions_handle_empty_input() -> None:
    """空の音は、空のサンプル・空の波形・音量0として扱う。"""
    assert pcm16_samples(b"\x01") == ()
    assert pcm16_frames_to_float([]).size == 0
    assert pcm16_frames_to_float([b""]).size == 0
    assert pcm16_rms(b"") == 0.0
    assert pcm16_rms(LOUD_CHUNK) == pytest.approx(1000.0)


def test_ensure_library_path_adds_onnxruntime_dir_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """ONNX Runtime のライブラリの場所を一度だけ足す。準備済みの印があれば何もしない。"""
    monkeypatch.delenv("ARGOS_WAKEWORD_LD_READY", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/lib")
    model.ensure_wakeword_library_path()
    added = model.os.environ["LD_LIBRARY_PATH"]
    assert added.endswith(":/usr/lib")
    model.ensure_wakeword_library_path()
    assert model.os.environ["LD_LIBRARY_PATH"] == added
    monkeypatch.delenv("LD_LIBRARY_PATH")
    model.ensure_wakeword_library_path()
    assert ":" not in model.os.environ["LD_LIBRARY_PATH"]
    monkeypatch.setenv("ARGOS_WAKEWORD_LD_READY", "1")
    monkeypatch.setenv("LD_LIBRARY_PATH", "")
    model.ensure_wakeword_library_path()
    assert model.os.environ["LD_LIBRARY_PATH"] == ""


def test_ensure_library_path_without_onnxruntime(monkeypatch: pytest.MonkeyPatch) -> None:
    """ONNX Runtime が入っていなければ何もしない。"""
    monkeypatch.delenv("ARGOS_WAKEWORD_LD_READY", raising=False)
    monkeypatch.setitem(__import__("sys").modules, "onnxruntime", None)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/lib")
    model.ensure_wakeword_library_path()
    assert model.os.environ["LD_LIBRARY_PATH"] == "/usr/lib"


class _Vad:
    """決まった確率を返す VAD。"""

    def __init__(self, probability: float) -> None:
        """返す確率を受け取る。"""
        self._probability = probability

    def predict(self, samples: np.ndarray) -> np.ndarray:
        """どのフレームも同じ確率を返す。"""
        return np.full(max(1, samples.size // 512), self._probability, dtype=np.float32)


def _recorder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    endpoint: SpeechEndpoint,
    vad: _Vad | None = None,
    callbacks: WakeWordCallbacks | None = None,
    recording: UtteranceRecording | None = None,
) -> UtteranceRecorder:
    """一時フォルダへ保存する録音機を作る。"""
    monkeypatch.setattr(utterance_recorder, "RECORDING_DIR", tmp_path)
    return UtteranceRecorder(
        recording or UtteranceRecording(min_seconds=0.0, max_seconds=5.0, silence_seconds=0.0, listen_wait_seconds=0.0),
        endpoint,
        callbacks or WakeWordCallbacks(on_recording_ready=lambda _path, **_kw: None),
        load_vad_model=lambda: vad,
        stop=threading.Event(),
    )


def _chunks(*chunks: bytes) -> object:
    """順に音を返し、尽きたら入力の終わりとして例外にする読み取り。"""
    remaining = list(chunks)

    def _read() -> bytes:
        """次の音を返す。"""
        if not remaining:
            raise RuntimeError("end")
        return remaining.pop(0)

    return _read


def test_rms_recording_stops_on_silence_and_saves_wav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """音量で決める方式では、無音になったところで止めて WAV に保存する。空の読み取りは飛ばす。"""
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="rms"))
    path = recorder.record(_chunks(LOUD_CHUNK, b"", QUIET_CHUNK, LOUD_CHUNK), [LOUD_CHUNK])
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 3 * 160


def test_rms_recording_waits_for_speech_after_wake_word(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """検知のあとまだ話していなければ、待つ長さを過ぎるまでは無音でも止めない。"""
    waiting = _recorder(
        tmp_path,
        monkeypatch,
        endpoint=SpeechEndpoint(mode="rms"),
        recording=UtteranceRecording(min_seconds=0.0, max_seconds=5.0, silence_seconds=0.0, listen_wait_seconds=60.0),
    )
    chunks = _chunks(QUIET_CHUNK, QUIET_CHUNK, LOUD_CHUNK, QUIET_CHUNK, LOUD_CHUNK)
    path = waiting.record(chunks, [LOUD_CHUNK], is_after_wake_word=True)
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 5 * 160
    expired = _recorder(
        tmp_path,
        monkeypatch,
        endpoint=SpeechEndpoint(mode="rms"),
        recording=UtteranceRecording(min_seconds=0.0, max_seconds=5.0, silence_seconds=0.0, listen_wait_seconds=0.0),
    )
    path = expired.record(_chunks(QUIET_CHUNK, LOUD_CHUNK), [LOUD_CHUNK], is_after_wake_word=True)
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 2 * 160


def test_rms_recording_returns_empty_when_nothing_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """何も録れなければ保存せず空文字を返す。"""
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="rms"))
    assert recorder.record(_chunks()) == ""


def test_rms_recording_stops_at_max_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """最大の長さに達したら、声が続いていても止める。"""
    recorder = _recorder(
        tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="rms"), recording=UtteranceRecording(max_seconds=0.0)
    )
    path = recorder.record(_chunks(LOUD_CHUNK, LOUD_CHUNK))
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 160


def test_rms_recording_extends_while_requested(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """延長を求められている間は、無音でも止めない。延長の判定が失敗したら延ばさない。"""
    answers = iter([True, True])

    def _should_continue() -> bool:
        """最初は延長し、そのあとは判定に失敗する。"""
        try:
            return next(answers)
        except StopIteration:
            raise ValueError("broken") from None

    callbacks = WakeWordCallbacks(on_recording_ready=lambda _path, **_kw: None, should_continue_recording=_should_continue)
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="rms"), callbacks=callbacks)
    path = recorder.record(_chunks(QUIET_CHUNK, QUIET_CHUNK, QUIET_CHUNK))
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 2 * 160


def test_recording_audio_is_passed_on_until_callback_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """録った音は呼び出し先へ渡す。渡せなくなっても録音は続ける。"""
    received: list[tuple[bytes, bool]] = []

    def _on_audio(data: bytes, pre_roll: bool = False) -> None:
        """前置きの音を受け取ったあとは失敗する。"""
        received.append((data, pre_roll))
        if len(received) >= 1 and not pre_roll:
            raise OSError("closed")

    callbacks = WakeWordCallbacks(on_recording_ready=lambda _path, **_kw: None, on_recording_audio=_on_audio)
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="rms"), callbacks=callbacks)
    assert recorder.record(_chunks(LOUD_CHUNK, QUIET_CHUNK), [LOUD_CHUNK, LOUD_CHUNK])
    assert [pre_roll for _data, pre_roll in received] == [True, True, False, False]


def test_vad_recording_stops_when_speech_ends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """VAD で発話の終わりが分かったら止める。"""
    monkeypatch.setattr("argos.services.wakeword.vad.estimate_endpoint_from_vad", lambda *_args, **_kwargs: 0.1)
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="vad", vad_check_seconds=0.0), vad=_Vad(0.0))
    path = recorder.record(_chunks(b"", LOUD_CHUNK, LOUD_CHUNK))
    with wave.open(path, "rb") as wav_file:
        assert wav_file.getnframes() == 160


def test_vad_recording_stops_at_max_seconds_or_end_of_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """発話が続けば最大の長さで止め、入力が終われば録れた分を保存する。"""
    monkeypatch.setattr("argos.services.wakeword.vad.estimate_endpoint_from_vad", lambda *_args, **_kwargs: None)
    endless = _recorder(
        tmp_path,
        monkeypatch,
        endpoint=SpeechEndpoint(mode="vad", vad_check_seconds=0.0),
        vad=_Vad(1.0),
        recording=UtteranceRecording(max_seconds=0.0),
    )
    assert endless.record(_chunks(LOUD_CHUNK, LOUD_CHUNK))
    short = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="vad", vad_check_seconds=60.0), vad=_Vad(1.0))
    assert short.record(_chunks(LOUD_CHUNK), [LOUD_CHUNK])


def test_vad_recording_falls_back_to_rms_without_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """VAD のモデルが使えなければ、音量で決める方式で録る。"""
    recorder = _recorder(tmp_path, monkeypatch, endpoint=SpeechEndpoint(mode="vad"), vad=None)
    assert recorder.record(_chunks(LOUD_CHUNK, QUIET_CHUNK))



def test_default_threshold_ignores_evaluation_file(tmp_path: Path) -> None:
    """学習時の評価ファイルは、読めても壊れていても既定のしきい値を変えない。"""
    assert model.load_default_threshold(tmp_path, 0.5) == 0.5
    (tmp_path / "argos_eval.json").write_text("{broken", encoding="utf-8")
    assert model.load_default_threshold(tmp_path, 0.5) == 0.5
    (tmp_path / "argos_eval.json").write_text('{"threshold": 0.9}', encoding="utf-8")
    assert model.load_default_threshold(tmp_path, 0.5) == 0.5
