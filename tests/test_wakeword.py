import json
import time
import wave
from collections import deque

import numpy as np
import pytest

import argos.services.wakeword.livekit as livekit_module
from argos.hardware.pcm16_resample import resample_pcm16
from argos.services.wakeword.listener_settings import (
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
    WakeWordDetection,
    WakeWordInput,
)
from argos.services.wakeword.livekit import WakeWordListener
from argos.services.wakeword.model import LiveKitWakeWordModel, load_default_threshold
from argos.services.wakeword.pcm16_frames import (
    pcm16_frames_to_float,
    pcm16_rms,
    pcm16_samples,
)
from argos.services.wakeword.vad import ListenWindow, detect_vad_segments, estimate_endpoint_from_vad

_DETECTION_OPTIONS = {"listen_mode", "interval_seconds", "chunk_ms", "min_actual_seconds", "score_log_path", "embedding_hef_path"}
_INPUT_OPTIONS = {"capture_sample_rate", "audio_source"}
_CALLBACK_OPTIONS = {"on_detected", "on_followup_expired", "should_continue_recording", "on_recording_audio"}
_RECORDING_OPTIONS = {
    "record_min_seconds": "min_seconds",
    "record_max_seconds": "max_seconds",
    "record_silence_seconds": "silence_seconds",
    "pre_roll_seconds": "pre_roll_seconds",
    "silence_rms_threshold": "silence_rms_threshold",
    "followup_seconds": "followup_seconds",
}
_ENDPOINT_OPTIONS = {
    "endpoint_mode": "mode",
    "vad_model_path": "vad_model_path",
    "vad_threshold": "vad_threshold",
    "vad_start_seconds": "vad_start_seconds",
    "vad_min_silence_seconds": "vad_min_silence_seconds",
    "vad_check_seconds": "vad_check_seconds",
}


def _listener(devices, model_dir, threshold, on_recording_ready, **options):
    """設定項目の名前から、待ち受けの設定のまとまりを組み立てて作る。"""
    def pick(names):
        return {name: options[name] for name in names if name in options}

    def rename(mapping):
        return {field: options[name] for name, field in mapping.items() if name in options}

    return WakeWordListener(
        WakeWordInput(tuple(devices), **pick(_INPUT_OPTIONS)),
        WakeWordDetection(model_dir, threshold, **pick(_DETECTION_OPTIONS)),
        WakeWordCallbacks(on_recording_ready, **pick(_CALLBACK_OPTIONS)),
        UtteranceRecording(**rename(_RECORDING_OPTIONS)),
        SpeechEndpoint(**rename(_ENDPOINT_OPTIONS)),
    )



class _FixedScorer:
    """いつも同じスコアを返すスコア計算器。"""

    def __init__(self, value):
        self._value = value

    def push(self, _samples):
        return None

    def reset(self):
        return None

    def score(self):
        return self._value


class _ResetRecorder(_FixedScorer):
    """リセットされたかを記録するスコア計算器。"""

    def __init__(self):
        super().__init__(0.0)
        self.reset_count = 0

    def reset(self):
        self.reset_count += 1


def test_wakeword_model_scorer_uses_classifier_session():
    """モデルが作るスコア計算器は、分類器のセッションでスコアを出す。"""

    class FakeClassifier:
        """固定スコアを返す分類器。"""

        def run(self, _outputs, inputs):
            assert inputs["embeddings"].shape == (1, 16, 96)
            return [np.array([[0.75]], dtype=np.float32)]

    model = LiveKitWakeWordModel.__new__(LiveKitWakeWordModel)
    model._mel_frontend = lambda audio: np.ones((1, 8, 32), dtype=np.float32)
    model._speech_embedding = lambda windows: np.ones((windows.shape[0], 96), dtype=np.float32)
    model._classifier = FakeClassifier()
    model._classifier_input_name = "embeddings"
    scorer = model.create_scorer()

    scorer.push(np.zeros(1280 * 30, dtype=np.int16))

    assert scorer.score() == 0.75


def test_load_default_threshold_reads_eval_json(tmp_path):
    """評価JSONがあっても設定値のしきい値を優先する。"""
    (tmp_path / "argos_eval.json").write_text(json.dumps({"optimal_threshold": 0.42}), encoding="utf-8")

    assert load_default_threshold(tmp_path, 0.5) == 0.5


def test_load_default_threshold_falls_back(tmp_path):
    """評価JSONがない場合は設定値を使う。"""
    assert load_default_threshold(tmp_path, 0.5) == 0.5


def test_wakeword_listener_writes_score_log(tmp_path):
    """指定されたファイルへ調査用スコアログを書き込む。"""
    log_path = tmp_path / "wakeword-score.log"
    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        score_log_path=str(log_path),
        on_recording_ready=lambda _path: None,
    )

    listener._append_score_log(0.42, 0.5, detected=False)
    listener._append_score_log(0.67, 0.5, detected=True)

    content = log_path.read_text(encoding="utf-8")
    assert "score=0.4200 threshold=0.5000 detected=0" in content
    assert "score=0.6700 threshold=0.5000 detected=1" in content


def test_pcm16_rms_returns_audio_level():
    """PCM16のRMS音量を計算する。"""
    assert pcm16_rms(b"\x00\x00\x00\x00") == 0.0
    assert pcm16_rms(b"\x00\x40\x00\xc0") > 0.0


def test_pcm16_frames_to_float_converts_audio():
    """PCM16フレーム列をfloat32音声へ変換する。"""
    samples = pcm16_frames_to_float([b"\x00\x40\x00\xc0"])

    assert samples.dtype == np.float32
    assert samples.tolist() == [0.5, -0.5]


def test_resample_pcm16_downsamples_48k_to_16k():
    """48kHzのPCM16を16kHzへ落とす。"""
    data = b"".join(int(value).to_bytes(2, "little", signed=True) for value in (0, 3, 6, 9, 12, 15))

    converted = resample_pcm16(data, 48000, 16000)

    assert pcm16_samples(converted) == (3, 12)


def test_estimate_endpoint_from_vad_detects_silence():
    """VAD確率列から発話終了位置を推定できる。"""
    probabilities = np.array([0.8] * 5 + [0.1] * 60, dtype=np.float32)

    endpoint = estimate_endpoint_from_vad(
        probabilities,
        threshold=0.5,
        min_silence_seconds=0.2,
        window=ListenWindow(min_seconds=0.1),
    )

    assert endpoint is not None


# VAD の窓1つは 512 / 16000 = 0.032 秒。前置き1秒は窓31個ぶん
PRE_ROLL_CHUNKS = 31


def _endpoint_after_wake_word(after_detection: list[float]) -> float | None:
    """前置きの1秒に呼びかけがあり、検知のあとに after_detection の確率が続くときの終わりを返す。"""
    pre_roll = [0.8] * 10 + [0.1] * (PRE_ROLL_CHUNKS - 10)
    return estimate_endpoint_from_vad(
        np.array(pre_roll + after_detection, dtype=np.float32),
        threshold=0.5,
        min_silence_seconds=0.2,
        window=ListenWindow(start_seconds=1.0, min_seconds=0.1, wait_seconds=1.0),
    )


def test_vad_endpoint_waits_for_speech_after_wake_word():
    """検知の前に黙っていても、検知のあと話し始めるまでは待ち、待つ長さを過ぎたら終える。"""
    assert _endpoint_after_wake_word([0.1] * 20) is None
    assert _endpoint_after_wake_word([0.1] * 40) == pytest.approx(10 * 512 / 16000)


def test_vad_endpoint_ends_after_speech_that_follows_wake_word():
    """検知のあとに話したら、待つ長さを待たずに、話し終えてからの無音で終える。"""
    endpoint = _endpoint_after_wake_word([0.1] * 5 + [0.8] * 5 + [0.1] * 10)

    assert endpoint == pytest.approx((PRE_ROLL_CHUNKS + 10) * 512 / 16000)


def test_detect_vad_segments_extracts_speech_ranges():
    """VAD確率列から発話区間を抽出できる。"""
    probabilities = np.array([0.1] * 3 + [0.8] * 10 + [0.1] * 20, dtype=np.float32)

    segments = detect_vad_segments(
        probabilities,
        threshold=0.5,
        min_speech_seconds=0.1,
        min_silence_seconds=0.2,
    )

    assert len(segments) == 1
    assert segments[0].end_seconds > segments[0].start_seconds


def test_wakeword_listener_records_after_detection(monkeypatch):
    """検知直前の音声も含めてWAV化してコールバックへ渡す。"""
    loud = (b"\x00\x40" * 1280)
    silence = (b"\x00\x00" * 1280)
    reads = [loud, loud, silence]
    ready = []

    class FakeStdout:
        def read(self, _size):
            return reads.pop(0) if reads else b""

    class FakeProc:
        stdout = FakeStdout()

        def poll(self):
            return None

        def send_signal(self, _signum):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    class FakeModel:
        def create_scorer(self):
            return _FixedScorer(0.9)

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode="rms",
        on_recording_ready=lambda path: (ready.append(path), listener.stop()),
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: FakeProc())

    listener._run_stream(FakeModel(), 0.5)

    assert ready
    assert ready[0].endswith(".wav")
    with wave.open(ready[0], "rb") as wav_file:
        assert wav_file.getnframes() == 1280 * 3


def test_vad_listen_mode_records_without_wakeword(monkeypatch):
    """VADモードでは連続発話を検知して呼びかけなしの録音を渡す。"""
    loud = b"\x00\x40" * 1280
    silence = b"\x00\x00" * 1280
    reads = [loud, loud, silence]
    detected = []
    ready = []

    class FakeStream:
        """テスト音声を順番に返す入力ストリーム。"""

        def read(self):
            return reads.pop(0) if reads else b""

        def close(self):
            return None

    class FakeVadModel:
        """入力を常に発話として判定するVAD。"""

        def predict(self, samples):
            return np.ones(max(1, int(np.ceil(samples.size / 512))), dtype=np.float32)

    def on_ready(path, followup=False):
        ready.append((path, followup))
        listener.stop()

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        listen_mode="vad",
        chunk_ms=80,
        vad_start_seconds=0.16,
        vad_check_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        endpoint_mode="rms",
        on_detected=lambda followup=False: detected.append(followup) or True,
        on_recording_ready=on_ready,
    )
    monkeypatch.setattr(listener, "_open_input_stream", lambda: FakeStream())

    listener._run_vad_stream(FakeVadModel())

    assert detected == [True]
    assert ready and ready[0][1] is True
    with wave.open(ready[0][0], "rb") as wav_file:
        assert wav_file.getnframes() == 1280 * 3


def test_vad_listen_mode_rejects_unknown_mode():
    """音声受付モードのタイプミスは起動時に明示する。"""
    with np.testing.assert_raises_regex(ValueError, "未対応の音声受付モード"):
        _listener(
            devices=("mic",),
            model_dir="/tmp/model",
            threshold=0.5,
            listen_mode="unknown",
            on_recording_ready=lambda _path: None,
        )


def test_wakeword_listener_clears_buffer_when_detection_ignored(monkeypatch):
    """アプリ側が検知を無視したら残音声バッファを捨てる。"""
    loud = (b"\x00\x40" * 1280)
    reads = [loud, loud, loud, loud]
    ready = []
    detected = 0

    class FakeStdout:
        def read(self, _size):
            return reads.pop(0) if reads else b""

    class FakeProc:
        stdout = FakeStdout()

        def poll(self):
            return None

        def send_signal(self, _signum):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    class FakeModel:
        def create_scorer(self):
            return _FixedScorer(0.9)

    def on_detected():
        nonlocal detected
        detected += 1
        if detected == 1:
            return False
        return True

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode="rms",
        on_detected=on_detected,
        on_recording_ready=lambda path: (ready.append(path), listener.stop()),
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: FakeProc())

    listener._run_stream(FakeModel(), 0.5)

    assert detected >= 2
    assert ready
    with wave.open(ready[0], "rb") as wav_file:
        assert wav_file.getnframes() == 1280 * 3


def test_wakeword_listener_records_with_vad(monkeypatch):
    """VAD終了判定でウェイクワード後のWAVを作成できる。"""
    loud = (b"\x00\x40" * 1280)
    silence = (b"\x00\x00" * 1280)
    reads = [loud, loud, silence, silence, silence]
    ready = []

    class FakeStdout:
        def read(self, _size):
            return reads.pop(0) if reads else b""

    class FakeProc:
        stdout = FakeStdout()

        def poll(self):
            return None

        def send_signal(self, _signum):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    class FakeModel:
        def create_scorer(self):
            return _FixedScorer(0.9)

    class FakeVadModel:
        def predict(self, samples):
            chunk_count = max(1, int(np.ceil(samples.size / 512)))
            probabilities = np.zeros(chunk_count, dtype=np.float32)
            probabilities[:5] = 0.8
            return probabilities

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode="vad",
        vad_min_silence_seconds=0.0,
        vad_check_seconds=0.0,
        on_recording_ready=lambda path: (ready.append(path), listener.stop()),
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: FakeProc())
    monkeypatch.setattr(listener, "_load_vad_model", lambda: FakeVadModel())

    listener._run_stream(FakeModel(), 0.5)

    assert ready
    with wave.open(ready[0], "rb") as wav_file:
        assert wav_file.getnframes() >= 1280 * 2


def test_wakeword_listener_records_on_followup(monkeypatch):
    """追いかけ受付窓の中では、ウェイクワード無しで発話を録音する。"""
    loud = (b"\x00\x40" * 1280)
    silence = (b"\x00\x00" * 1280)
    reads = [loud, silence]
    ready = []
    detected = []

    class FakeStdout:
        def read(self, _size):
            return reads.pop(0) if reads else b""

    class FakeProc:
        stdout = FakeStdout()

        def poll(self):
            return None

        def send_signal(self, _signum):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    class FakeModel:
        def create_scorer(self):
            return _FixedScorer(0.0)  # ウェイクワードは検知させない

    def on_ready(path, followup=False):
        ready.append((path, followup))
        listener.stop()

    def on_detected(followup=False):
        detected.append(followup)
        return True

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode="rms",
        followup_seconds=5.0,
        on_detected=on_detected,
        on_recording_ready=on_ready,
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: FakeProc())
    monkeypatch.setattr(livekit_module, "FOLLOWUP_SETTLE_SECONDS", 0.0)
    listener.arm_followup()

    listener._run_stream(FakeModel(), 0.5)

    assert detected == [True]
    assert ready and ready[0][1] is True
    assert ready[0][0].endswith(".wav")


def test_wakeword_followup_expires_calls_callback():
    """締め切りを過ぎた追いかけ受付窓は on_followup_expired を呼んで閉じる。"""
    expired = []
    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        on_recording_ready=lambda *a, **k: None,
        on_followup_expired=lambda: expired.append(True),
        followup_seconds=3.0,
    )
    listener._followup_deadline = time.monotonic() - 1.0

    consumed = listener._handle_followup(b"\x00\x00" * 1280, None, _ResetRecorder(), deque())

    assert consumed is True
    assert expired == [True]
    assert listener._followup_deadline == 0.0


def _followup_listener(detected):
    """追いかけ受付窓の判定だけを確かめるための待ち受けを作る。"""
    return _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        on_detected=lambda followup=False: detected.append(followup) or True,
        on_recording_ready=lambda *a, **k: None,
        followup_seconds=3.0,
    )


def test_followup_discards_audio_captured_before_the_window():
    """窓を開く前に溜まった音声（ARGOS 自身の読み上げを含む）は、録音の前置きに使わない。"""
    detected = []
    listener = _followup_listener(detected)
    scorer, raw_ring = _ResetRecorder(), deque([b"ARGOS speech"])
    listener.arm_followup()

    consumed = listener._handle_followup(b"\x00\x00" * 1280, None, scorer, raw_ring)

    assert consumed is False
    assert not raw_ring and scorer.reset_count == 1
    assert detected == []


def test_followup_ignores_loud_audio_until_reverb_settles():
    """読み上げの残響が消えるまでは、大きな音でも発話として数えない。"""
    detected = []
    listener = _followup_listener(detected)
    listener.arm_followup()
    raw_ring = deque([b"tail"])

    consumed = listener._handle_followup(b"\x00\x40" * 1280, None, _ResetRecorder(), raw_ring)

    assert consumed is False
    assert not raw_ring
    assert detected == []
    assert listener._followup_deadline > listener._followup_listen_from


def test_arm_followup_noop_when_disabled():
    """followup_seconds が0なら arm_followup は窓を開かない。"""
    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        on_recording_ready=lambda *a, **k: None,
        followup_seconds=0.0,
    )

    listener.arm_followup()

    assert listener._followup_deadline == 0.0


def test_wakeword_listener_reports_open_failure(monkeypatch):
    """入力デバイスを開けない場合はエラーにする。"""
    class FakeFailedProc:
        stderr = None

        def poll(self):
            return 1

    monkeypatch.setattr("argos.services.wakeword.input_stream.subprocess.Popen", lambda *args, **kwargs: FakeFailedProc())
    listener = _listener(("missing",), "/tmp/model", 0.5, lambda _path: None)

    try:
        listener._open_arecord()
    except RuntimeError as exc:
        assert "開けません" in str(exc)
    else:
        raise AssertionError("RuntimeErrorが発生しませんでした")


class _FakeArecord:
    """読み出す音声を決めた arecord の偽物。"""

    def __init__(self, reads):
        self.stdout = self
        self._reads = reads

    def read(self, _size):
        return self._reads.pop(0) if self._reads else b""

    def poll(self):
        return None

    def send_signal(self, _signum):
        return None

    def wait(self, timeout=None):
        return 0

    def kill(self):
        return None


class _AlwaysDetect:
    def create_scorer(self):
        return _FixedScorer(0.9)


@pytest.mark.parametrize("endpoint_mode", ["rms", "vad"])
def test_wakeword_listener_streams_recording_audio(monkeypatch, endpoint_mode):
    """検知後に録音する音声を、先読み分は pre_roll=True を付けて、録りながら渡す。"""
    loud = b"\x00\x40" * 1280
    silence = b"\x00\x00" * 1280
    reads = [loud, loud, silence, silence, silence]
    emitted = []

    class FakeVadModel:
        def predict(self, samples):
            chunk_count = max(1, int(np.ceil(samples.size / 512)))
            probabilities = np.zeros(chunk_count, dtype=np.float32)
            probabilities[:5] = 0.8
            return probabilities

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode=endpoint_mode,
        vad_min_silence_seconds=0.0,
        vad_check_seconds=0.0,
        on_recording_ready=lambda path: listener.stop(),
        on_recording_audio=lambda data, pre_roll=False: emitted.append((len(data), pre_roll)),
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: _FakeArecord(reads))
    monkeypatch.setattr(listener, "_load_vad_model", lambda: FakeVadModel())

    listener._run_stream(_AlwaysDetect(), 0.5)

    assert emitted
    assert emitted[0][1] is True
    assert emitted[-1][1] is False


def test_wakeword_listener_keeps_recording_when_audio_callback_fails(monkeypatch):
    """音声の渡し先が失敗しても、録音は最後まで続ける。"""
    loud = b"\x00\x40" * 1280
    silence = b"\x00\x00" * 1280
    reads = [loud, loud, silence]
    ready = []

    def broken(data, pre_roll=False):
        raise RuntimeError("送信先の失敗")

    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        interval_seconds=0.0,
        record_min_seconds=0.0,
        record_silence_seconds=0.0,
        min_actual_seconds=0.0,
        endpoint_mode="rms",
        on_recording_ready=lambda path: (ready.append(path), listener.stop()),
        on_recording_audio=broken,
    )
    monkeypatch.setattr(listener, "_open_arecord", lambda: _FakeArecord(reads))

    listener._run_stream(_AlwaysDetect(), 0.5)

    with wave.open(ready[0], "rb") as wav_file:
        assert wav_file.getnframes() == 1280 * 3


def test_next_score_waits_for_enough_audio_and_logs_best_score(monkeypatch):
    """音が足りないうちは採点せず、記録の間隔を過ぎたら最高スコアを書き出す。"""
    listener = _followup_listener([])
    logged = []
    monkeypatch.setattr(listener, "_append_score_log", lambda score, threshold, *, detected: logged.append(score))
    listener._min_actual_seconds = 0.1
    listener._interval_seconds = 0.0
    progress = livekit_module._StreamProgress(last_score_log=time.monotonic() - 2.0)
    scorer = _FixedScorer(0.7)

    assert listener._next_score(scorer, b"\x00\x00" * 800, progress, 0.5) is None
    assert listener._next_score(scorer, b"\x00\x00" * 800, progress, 0.5) == 0.7

    assert logged == [0.7]
    assert progress.best_score_since_log == 0.0


def test_handle_wake_word_ignored_by_app_resets_without_recording():
    """アプリ側が検知を無視したら、録音せずに採点器と前置きの音声を捨てる。"""
    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        on_detected=lambda followup=False: False,
        on_recording_ready=lambda *a, **k: pytest.fail("録音してはいけない"),
    )
    scorer, raw_ring = _ResetRecorder(), deque([b"pre"])
    progress = livekit_module._StreamProgress(last_score_log=0.0, actual_samples=100)

    listener._handle_wake_word(0.9, 0.5, livekit_module._ListenContext(None, scorer, raw_ring), progress)

    assert scorer.reset_count == 1 and not raw_ring
    assert progress.actual_samples == 0
    assert listener.last_detected_score == 0.9


def test_record_followup_skips_recording_when_app_declines():
    """追いかけ受付の発話でも、アプリ側が受け付けなければ録音しない。"""
    listener = _listener(
        devices=("mic",),
        model_dir="/tmp/model",
        threshold=0.5,
        on_detected=lambda followup=False: False,
        on_recording_ready=lambda *a, **k: pytest.fail("録音してはいけない"),
    )
    listener._followup_deadline = time.monotonic() + 5
    scorer, raw_ring = _ResetRecorder(), deque([b"pre"])

    listener._record_followup(livekit_module._ListenContext(None, scorer, raw_ring))

    assert listener._followup_deadline == 0.0
    assert scorer.reset_count == 1 and not raw_ring
