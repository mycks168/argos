import json
import sys
import types
import wave

from argos.hardware.recording import check_audio_level
from argos.services.stt.gateway import SttGatewayClient
from argos.services.stt.whisper import FasterWhisperClient
from argos.services.tts.filter import TtsFilterClient
from argos.services.tts.kokoro import KokoroClient
from argos.services.tts.voicevox import VoicevoxClient, VoicevoxVoice


class Response:
    def __init__(self, status_code=200, payload=None, content=b"wav", text="", headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content
        self.text = text or json.dumps(self._payload)
        self.headers = headers or {}

    def json(self):
        return self._payload


def test_check_audio_level(tmp_path):
    wav_path = tmp_path / "sample.wav"
    with wave.open(str(wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes((1000).to_bytes(2, "little", signed=True) * 10)

    assert check_audio_level(str(wav_path)) == 1000


def test_stt_gateway_transcribe(monkeypatch, tmp_path):
    wav_path = tmp_path / "utterance-1234abcd.wav"
    wav_path.write_bytes(b"RIFFdata")
    client = SttGatewayClient("http://stt", "ja", "token")

    def fake_post(url, files, data, headers, timeout):
        assert url == "http://stt/transcribe"
        filename, file_obj, content_type = files["file"]
        assert filename == "utterance-1234abcd.wav"
        assert file_obj == b"RIFFdata"
        assert content_type == "audio/wav"
        assert data == {"language": "ja"}
        assert headers == {"Authorization": "Bearer token"}
        return Response(payload={"ok": True, "text": "こんにちは"})

    monkeypatch.setattr(client._session, "post", fake_post)

    assert client.transcribe(str(wav_path)) == "こんにちは"


def test_stt_gateway_transcribe_opus(monkeypatch, tmp_path):
    """Opus送信有効時はWAVをエンコードし.opus名・audio/opusで送る。"""
    wav_path = tmp_path / "utterance-1234abcd.wav"
    wav_path.write_bytes(b"RIFFdata")
    monkeypatch.setattr(
        "argos.services.stt.gateway.encode_wav_to_opus",
        lambda data, bitrate: b"OGGopus:" + data + b":" + bitrate.encode(),
    )
    client = SttGatewayClient("http://stt", "ja", "token", use_opus=True, opus_bitrate="16k")

    def fake_post(url, files, data, headers, timeout):
        filename, payload, content_type = files["file"]
        assert filename == "utterance-1234abcd.opus"
        assert payload == b"OGGopus:RIFFdata:16k"
        assert content_type == "audio/opus"
        return Response(payload={"ok": True, "text": "こんにちは"})

    monkeypatch.setattr(client._session, "post", fake_post)

    assert client.transcribe(str(wav_path)) == "こんにちは"


def test_voicevox_synthesize_opus(monkeypatch):
    """Opus受信有効時はAcceptを付け、opus応答をWAVへデコードする。"""
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/audio_query"):
            return Response(payload={"speedScale": 1.0})
        return Response(content=b"OggSopus-bytes", headers={"Content-Type": "audio/opus"})

    monkeypatch.setattr("argos.services.tts.voicevox.requests.post", fake_post)
    monkeypatch.setattr(
        "argos.services.tts.voicevox.decode_opus_to_wav",
        lambda data: b"decoded-wav:" + data,
    )
    client = VoicevoxClient("http://voicevox", VoicevoxVoice(2, 48000, 1.1), accept_opus=True)

    assert client.synthesize("こんにちは") == b"decoded-wav:OggSopus-bytes"
    assert calls[1][1]["headers"]["Accept"] == "audio/opus"


def test_voicevox_synthesize_without_opus_keeps_wav(monkeypatch):
    """Opus受信無効時はAcceptを付けずWAVをそのまま返す。"""
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/audio_query"):
            return Response(payload={"speedScale": 1.0})
        return Response(content=b"wave-bytes", headers={"Content-Type": "audio/wav"})

    monkeypatch.setattr("argos.services.tts.voicevox.requests.post", fake_post)
    client = VoicevoxClient("http://voicevox", VoicevoxVoice(2, 48000, 1.1))

    assert client.synthesize("こんにちは") == b"wave-bytes"
    assert "Accept" not in calls[1][1]["headers"]


def test_faster_whisper_transcribe(monkeypatch, tmp_path):
    """faster-whisperでWAVを文字起こしする。"""
    wav_path = tmp_path / "sample.wav"
    wav_path.write_bytes(b"RIFFdata")
    calls = []

    class Segment:
        def __init__(self, text):
            self.text = text

    class FakeWhisperModel:
        def __init__(self, model_size, device, compute_type):
            calls.append(("init", model_size, device, compute_type))

        def transcribe(self, wav_path, language):
            calls.append(("transcribe", wav_path, language))
            return [Segment("こんにちは"), Segment("世界")], object()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisperModel))
    client = FasterWhisperClient("small", "ja", "auto", "int8")

    assert client.transcribe(str(wav_path)) == "こんにちは世界"
    assert calls[0] == ("init", "small", "auto", "int8")
    assert calls[1] == ("transcribe", str(wav_path), "ja")


def test_tts_filter_normalize(monkeypatch):
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append((url, json, headers))
        text = json["text"]
        if text == "README":
            return Response(payload={"normalized": "リードミー"})
        return Response(payload={"normalized": text})

    monkeypatch.setattr("argos.services.tts.filter.requests.post", fake_post)
    client = TtsFilterClient("http://filter", "token")

    assert client.normalize("README") == "リードミー"
    assert calls[0][2]["Authorization"] == "Bearer token"
    assert client.normalize("5タップされた") == "5タップされた"


def test_voicevox_synthesize(monkeypatch):
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/audio_query"):
            return Response(payload={"speedScale": 1.0})
        return Response(content=b"wave-bytes")

    monkeypatch.setattr("argos.services.tts.voicevox.requests.post", fake_post)
    client = VoicevoxClient("http://voicevox", VoicevoxVoice(2, 48000, 1.1))

    assert client.synthesize("こんにちは") == b"wave-bytes"
    assert calls[0][0] == "http://voicevox/audio_query"
    assert calls[0][1]["params"]["speaker"] == 2
    assert calls[1][1]["params"]["speaker"] == 2
    assert calls[1][1]["json"]["outputSamplingRate"] == 48000
    assert calls[1][1]["json"]["speedScale"] == 1.1


def test_voicevox_synthesize_accepts_speaker_override(monkeypatch):
    """合成ごとにVOICEVOX話者IDを上書きできる。"""
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/audio_query"):
            return Response(payload={"speedScale": 1.0})
        return Response(content=b"wave-bytes")

    monkeypatch.setattr("argos.services.tts.voicevox.requests.post", fake_post)
    client = VoicevoxClient("http://voicevox", VoicevoxVoice(2, 48000, 1.1))

    assert client.synthesize("こんにちは", speaker=8) == b"wave-bytes"
    assert calls[0][1]["params"]["speaker"] == 8
    assert calls[1][1]["params"]["speaker"] == 8


def test_voicevox_synthesize_uses_bearer_token(monkeypatch):
    """VOICEVOXへの各リクエストにBearer認証を付ける。"""
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/audio_query"):
            return Response(payload={"speedScale": 1.0})
        return Response(content=b"wave-bytes")

    monkeypatch.setattr("argos.services.tts.voicevox.requests.post", fake_post)
    client = VoicevoxClient("http://voicevox", VoicevoxVoice(2, 48000, 1.1), bearer_token="voice-token")

    assert client.synthesize("こんにちは") == b"wave-bytes"
    assert calls[0][1]["headers"]["Authorization"] == "Bearer voice-token"
    assert calls[1][1]["headers"]["Authorization"] == "Bearer voice-token"
    assert calls[1][1]["headers"]["Content-Type"] == "application/json"


def test_kokoro_synthesize_uses_japanese_pipeline(monkeypatch):
    """Kokoroの日本語パイプラインからWAVを生成する。"""
    calls = []

    class Result:
        audio = [0.0, 0.1]

    class FakePipeline:
        def __init__(self, lang_code, repo_id):
            calls.append(("init", lang_code, repo_id))

        def __call__(self, text, voice, speed):
            calls.append(("call", text, voice, speed))
            return [Result()]

    fake_numpy = types.SimpleNamespace(concatenate=lambda parts: parts[0])

    def fake_write(buffer, samples, sample_rate, format, subtype):
        calls.append(("write", samples, sample_rate, format, subtype))
        buffer.write(b"wav")

    fake_soundfile = types.SimpleNamespace(write=fake_write)
    monkeypatch.setitem(sys.modules, "kokoro", types.SimpleNamespace(KPipeline=FakePipeline))
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy)
    monkeypatch.setitem(sys.modules, "soundfile", fake_soundfile)

    client = KokoroClient("jf_alpha", 1.2, "repo", 24000)

    assert client.synthesize("こんにちは") == b"wav"
    assert calls[0] == ("init", "j", "repo")
    assert calls[1] == ("call", "こんにちは", "jf_alpha", 1.2)
    assert calls[2] == ("write", [0.0, 0.1], 24000, "WAV", "PCM_16")
