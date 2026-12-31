"""端末の1ターン・スロット操作・ARGOS 本体の口（terminal_turn / terminal_slots / terminal_gateway）のテスト。"""

import time
from dataclasses import replace

import pytest
from test_app import _patch_app, _settings

from argos.config.settings import Settings
from argos.core.app import ArgosApp
from argos.core.terminal_turn_request import TurnRequest
from argos.services.agent.runner.client import RunnerSlotBusyError


def _run(app, wav_bytes=None, **options):
    """端末のターンを進め、イベントを全部返す。"""
    return list(app._terminal_turns.run(TurnRequest(wav_bytes, **options)))


def _replace_hooks(app, **hooks):
    """端末のターンが呼ぶ ARGOS 側の操作を差し替える。"""
    turns = app._terminal_turns
    turns._hooks = replace(turns._hooks, **hooks)


def test_turn_requires_both_slot_name_and_provider(monkeypatch):
    """スロット名だけを指定したターンは、エラーを返して進めない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert _run(app, text="質問", slot_name="作業") == [{"event": "error", "message": "スロット名とproviderが必要です"}]


def test_turn_rejects_unknown_slot(monkeypatch):
    """設定にないスロットを指定したターンは、エラーを返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    events = _run(app, text="質問", slot_name="無い", slot_provider="codex")

    assert events == [{"event": "error", "message": "エージェントスロットが見つかりません"}]


def test_turn_rejects_blank_text(monkeypatch):
    """空白だけのテキスト入力は、エージェントへ渡さずにエラーを返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert _run(app, text="   ", want_audio=False) == [{"event": "error", "message": "テキストが空です"}]
    assert app._agent.asked == []


def test_turn_reports_transcription_failure_and_removes_recording(monkeypatch):
    """文字起こしに失敗したら、エラーを知らせ、録音の一時ファイルを消す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    reported, removed = [], []

    def failing_transcribe(_path):
        """文字起こしの失敗を起こす。"""
        raise RuntimeError("STT停止")

    _replace_hooks(
        app,
        transcribe_wav=failing_transcribe,
        report_error=lambda label, exc: reported.append((label, str(exc))),
        remove_file=removed.append,
    )

    events = _run(app, b"RIFFDATA")

    assert events == [{"event": "error", "message": "文字起こしに失敗しました"}]
    assert reported == [("文字起こし", "STT停止")]
    assert len(removed) == 1 and removed[0].endswith(".wav")


def test_turn_reports_busy_runner_slot(monkeypatch):
    """Runner のスロットが前の応答を処理中なら、その旨を端末へ返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def busy_stream(_text):
        """前のジョブが処理中であることを知らせる。"""
        raise RunnerSlotBusyError("処理中")
        yield ""

    monkeypatch.setattr(app._agent, "ask_stream", busy_stream)

    events = _run(app, text="質問", want_audio=False)

    assert events[-1] == {"event": "error", "message": "前の応答がまだ処理中です", "code": "busy"}


def test_text_turn_skips_empty_deltas(monkeypatch):
    """文だけのターンは、空の差分を端末へ送らない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._agent, "ask_stream", lambda _text: iter(["", "応", "", "答"]))

    events = _run(app, text="質問", want_audio=False)

    assert [event.get("delta") for event in events if event["event"] == "text"] == ["応", "答"]
    assert events[-1] == {"event": "done", "text": "応答"}


def test_voice_turn_sends_prompt_as_spoken(monkeypatch):
    """声のターンでも、依頼の文には何も足さない（音声で話す指示は、エージェントの起動時に渡す）。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda text, _slot_key: text.encode())
    monkeypatch.setattr(app._speech, "synthesize_response_stream", lambda deltas, slot_key="": iter([("text", "".join(deltas))]))
    asked: list[str] = []
    monkeypatch.setattr(app._agent, "ask_stream", lambda text: asked.append(text) or iter(["応答"]))

    _run(app, text="質問", first_reply=lambda: "調べるね。")

    assert asked == ["質問"]
    assert [message["text"] for message in app._dashboard_state.snapshot()["messages"] if message["role"] == "user"][-1] == "質問"


def test_voice_turn_relays_every_delta_after_progress(monkeypatch):
    """進み具合の音声を出すターンでも、最初の差分のあとの差分を順に返す。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "agent_progress_first_delay_seconds": 10.0})
    app = ArgosApp(settings)
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda text, _slot_key: text.encode())
    monkeypatch.setattr(
        app._speech,
        "synthesize_response_stream",
        lambda deltas, slot_key="": iter([("text", delta) for delta in deltas]),
    )

    def two_deltas(_text):
        """少し待ってから2つの差分を返す。"""
        time.sleep(0.01)
        yield "前半"
        yield "後半"

    monkeypatch.setattr(app._agent, "ask_stream", two_deltas)

    events = _run(app, text="質問", first_reply=lambda: "最初の返事")

    assert [event["text"] for event in events if event["event"] == "progress"] == ["最初の返事"]
    assert events[-1] == {"event": "done", "text": "前半後半"}


def test_slot_history_returns_known_slot_messages(monkeypatch):
    """設定にあるスロットの会話履歴を返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.add_message_to_slot("作業", "codex", "user", "こんにちは")

    history = app._terminal_gateway.slot_history("作業", "codex")

    assert [message["text"] for message in history["messages"]] == ["こんにちは"]


def test_slot_history_rejects_unknown_slot(monkeypatch):
    """設定にないスロットの会話履歴は求められない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    with pytest.raises(ValueError, match="エージェントスロットが見つかりません"):
        app._terminal_gateway.slot_history("無い", "codex")


def test_gateway_claims_turn_id_once(monkeypatch):
    """送り直しの発話 ID は、1回目だけ受け取る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._terminal_gateway.claim_turn_id("turn-1") is True
    assert app._terminal_gateway.claim_turn_id("turn-1") is False


def test_gateway_process_turn_runs_text_turn(monkeypatch):
    """本体の口からのテキストのターンは、端末のターンとして進む。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    events = list(app._terminal_gateway.process_turn(text="質問", want_audio=False))

    assert events[-1] == {"event": "done", "text": "応答"}


@pytest.mark.parametrize(("transcript", "asked"), [("天気は", []), ("アルゴス、天気は", ["天気は"])])
def test_gateway_checks_called_turns_before_the_agent(monkeypatch, transcript, asked):
    """呼びかけで始まった送り直しの発話は、呼びかけを確かめてから、呼びかけを除いて渡す。通らなければ黙って終える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(replace(_settings(), wakeword_verify="wakeword"))
    _replace_hooks(app, transcribe_wav=lambda _path: transcript, remove_file=lambda _path: None)
    received: list[str] = []
    monkeypatch.setattr(app._agent, "ask_stream", lambda text: received.append(text) or iter(["応答"]))

    events = list(app._terminal_gateway.process_called_turn(b"RIFFDATA", None, False, ("", "")))

    assert received == asked
    if not asked:
        assert events == [{"event": "done", "text": ""}]
    else:
        assert {"event": "transcript", "text": "天気は"} in events


def test_gateway_open_stream_turn_builds_turn(monkeypatch):
    """ストリーミングの発話を、送り先と一緒に作る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    turn = app._terminal_gateway.open_stream_turn("turn-1", ("", ""), lambda _event: None)

    assert turn is not None


def test_gateway_yields_called_turns_to_the_mothership(monkeypatch):
    """呼びかけの発話は、母艦の呼びかけの記録と照らし合わせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    gateway = app._terminal_gateway

    assert gateway.open_called_turn("turn-1", ("", ""), lambda _event: None, lambda: None) is not None
    assert gateway.is_resent_call_superseded(5.0, 0.0) is False
    app._wakeword._parts.calls.begin()
    app._wakeword._parts.calls.settle(True)
    assert gateway.is_resent_call_superseded(5.0, 0.0) is True
    assert gateway.is_resent_call_superseded(9.0, 5.0) is False


def test_stream_ports_open_stt_without_gateway(monkeypatch):
    """stt-gateway を使わない設定では、発話を始めない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    gateway = app._terminal_gateway
    gateway._parts = replace(gateway._parts, stt_stream=None)

    ports = gateway._stream_ports(("", ""))

    assert ports.open_stt(lambda _text, _seq: None) is None


def test_stream_ports_open_stt_opens_and_survives_failure(monkeypatch):
    """stt-gateway へ発話を送り始め、始められなければ None を返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    gateway = app._terminal_gateway
    opened = []

    class FakeStream:
        """発話の開始を記録し、2回目は失敗する stt-gateway。"""

        def open(self, sample_rate, *, on_backchannel):
            """1回目は発話を返し、2回目は失敗する。"""
            opened.append(sample_rate)
            if len(opened) > 1:
                raise OSError("接続できない")
            return "発話"

    gateway._parts = replace(gateway._parts, stt_stream=FakeStream())
    ports = gateway._stream_ports(("", ""))

    assert ports.open_stt(lambda _text, _seq: None) == "発話"
    assert ports.open_stt(lambda _text, _seq: None) is None
    assert opened == [app._settings.audio.sample_rate] * 2


def test_stream_ports_run_turn_answers_in_slot(monkeypatch):
    """ストリーミングの発話の文字起こしは、指定のスロットで答える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(
        app._speech,
        "synthesize_response_stream",
        lambda deltas, slot_key="": iter([("text", "".join(deltas))]),
    )

    ports = app._terminal_gateway._stream_ports(("作業", "codex"))
    events = list(ports.run_turn("質問", lambda: None))

    assert events[-1] == {"event": "done", "text": "応答"}
    assert app._agent.targeted == [("作業", "codex", "質問")]


def test_voice_turn_tells_busy_runner_slot(monkeypatch, capsys):
    """母艦の会話でも、Runner のスロットが処理中ならその旨を読み上げる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def busy_stream(_text):
        """前のジョブが処理中であることを知らせる。"""
        raise RunnerSlotBusyError("処理中")
        yield ""

    monkeypatch.setattr(app._agent, "ask_stream", busy_stream)

    app._voice_turn.handle_text("質問")

    assert "前の応答がまだ処理中だよ。少し待ってね。" in capsys.readouterr().out
