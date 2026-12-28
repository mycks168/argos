"""端末からのストリーミング（WebSocket /api/terminal/stream）のテスト。"""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable, Iterator
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_terminal_api import FakeTerminalHandler, _request, _start_server
from websockets.exceptions import InvalidHandshake
from websockets.sync.client import connect

from argos.core.terminal_stream_turn import TerminalStreamPorts, TerminalStreamTurn
from argos.core.terminal_turn_ids import TerminalTurnIds
from argos.services.dashboard import terminal_stream_endpoint
from argos.services.dashboard.terminal_stream_endpoint import StartError, parse_start
from argos.services.stt.stream_settings import SttStreamError

TURN_ID = "4f9c2a10-1111-2222-3333-444455556666"


class FakeStreamTurn:
    """DashboardServer から見た発話。受け取った音声と呼ばれた操作を記録する。"""

    def __init__(self, can_start: bool, events: list[dict[str, object]], send_event) -> None:
        """start の可否、finish で返すイベント、相槌を送る関数を保持する。"""
        self.can_start = can_start
        self.events = events
        self.send_event = send_event
        self.packets: list[bytes] = []
        self.cancelled = threading.Event()

    def start(self) -> bool:
        """始められるかを返し、始められたら相槌を 1 つ送る。"""
        if self.can_start:
            self.send_event({"event": "backchannel", "text": "うん", "offset_ms": 20, "format": "wav", "data": ""})
        return self.can_start

    def feed(self, packet: bytes) -> None:
        """受け取ったパケットを記録する。"""
        self.packets.append(packet)

    def finish(self) -> Iterator[dict[str, object]]:
        """決めておいたイベントを返す。"""
        yield from self.events

    def cancel(self) -> None:
        """取り消されたことを記録する。"""
        self.cancelled.set()


class StreamHandler(FakeTerminalHandler):
    """ストリーミングにも答える端末ハンドラ。"""

    def __init__(self, can_start: bool = True, events: list[dict[str, object]] | None = None) -> None:
        """発話の作り方と、受け取り済みの発話 ID を用意する。"""
        super().__init__([{"event": "done", "text": "送り直し"}])
        self.can_start = can_start
        self.events = events if events is not None else [
            {"event": "transcript", "text": "こんにちは"},
            {"event": "audio", "seq": 0, "format": "wav", "data": "d2F2"},
            {"event": "done", "text": "やあ"},
        ]
        self.turns: list[tuple[str, tuple[str, str], FakeStreamTurn]] = []
        self.turn_ids = TerminalTurnIds()

    def open_stream_turn(self, turn_id, slot, send_event):
        """発話を作って記録する。"""
        turn = FakeStreamTurn(self.can_start, self.events, send_event)
        self.turns.append((turn_id, slot, turn))
        return turn

    def claim_turn_id(self, turn_id):
        """発話 ID を受け取り済みにする。"""
        return self.turn_ids.claim(turn_id)


def _ws_url(base_url: str) -> str:
    """HTTP のベース URL から WebSocket の URL を作る。"""
    return base_url.replace("http://", "ws://") + "/api/terminal/stream"


def _events(ws) -> list[dict[str, object]]:
    """閉じられるまでに届いたイベントを返す。"""
    return [json.loads(message) for message in ws]


def _start(**fields) -> str:
    """start のメッセージを作る。"""
    return json.dumps({"type": "start", "turn_id": TURN_ID, **fields})


def test_stream_relays_packets_and_returns_turn_events(monkeypatch):
    """押している間のパケットを渡し、相槌と端末ターンのイベントを返す。opus を求めたら音声を変換する。"""
    encoded: list[bytes] = []

    def fake_encode(wav: bytes) -> bytes:
        encoded.append(wav)
        return b"ogg"

    monkeypatch.setattr("argos.services.dashboard.terminal_events.encode_wav_to_opus", fake_encode)
    handler = StreamHandler()
    server, base_url = _start_server(handler)
    try:
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            ws.send(_start(name="作業", provider="codex", audio="opus"))
            ws.send(b"\x01" * 40)
            ws.send(b"\x02" * 40)
            ws.send(json.dumps({"type": "end"}))
            events = _events(ws)
    finally:
        server.stop()
    assert [event["event"] for event in events] == ["backchannel", "started", "transcript", "audio", "done"]
    assert events[3]["format"] == "opus"
    assert len(encoded) == 1  # 音声のないイベントは変換に回さない
    turn_id, slot, turn = handler.turns[0]
    assert (turn_id, slot) == (TURN_ID, ("作業", "codex"))
    assert turn.packets == [b"\x01" * 40, b"\x02" * 40]


def test_stream_cancel_and_disconnect_do_not_run_turn():
    """取り消し・切断では、エージェントへ何も渡さずに閉じる。"""
    handler = StreamHandler()
    server, base_url = _start_server(handler)
    try:
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            ws.send(_start())
            ws.send(json.dumps({"type": "cancel"}))
            assert [event["event"] for event in _events(ws)] == ["backchannel", "started"]
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            ws.send(_start())
            ws.recv(timeout=5)
            ws.recv(timeout=5)
        assert handler.turns[1][2].cancelled.wait(5)
    finally:
        server.stop()
    assert handler.turns[0][2].cancelled.is_set()


def test_stream_reports_stt_unavailable_and_bad_start():
    """stt-gateway を使えなければ stt_unavailable を、start が不正なら理由を返して閉じる。"""
    handler = StreamHandler(can_start=False)
    server, base_url = _start_server(handler)
    try:
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            ws.send(_start())
            assert _events(ws) == [
                {"event": "error", "code": "stt_unavailable", "message": "stt-gateway のストリーミングを使えません"}
            ]
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            ws.send(json.dumps({"type": "start", "turn_id": "bad id"}))
            assert _events(ws) == [{"event": "error", "message": "turn_id が不正です"}]
    finally:
        server.stop()


def test_wakeword_call_is_opened_as_a_yielding_turn():
    """「アルゴス」で始まった発話は、母艦に譲ることのある発話として作り、端末が答えると決まったら声を端末へ向ける。"""
    handler = StreamHandler()
    handler.use_terminal_speech = Mock()
    server, base_url = _start_server(handler)
    headers = {"Authorization": "Bearer secret", "X-Argos-Notice-Listener": "1", "X-Argos-Wakeword": "1"}
    try:
        with connect(_ws_url(base_url), additional_headers=headers) as ws:
            handler.use_terminal_speech.assert_not_called()
            ws.send(_start())
            ws.send(json.dumps({"type": "end"}))
            _events(ws)
    finally:
        server.stop()
    assert handler.called_turns == 1
    handler.use_terminal_speech.assert_called_once()


@pytest.mark.parametrize("is_superseded", [True, False])
def test_resent_wakeword_call_yields_to_the_mothership(is_superseded):
    """送り直された呼びかけの発話も、母艦が答えるなら 409 で断り、声の出力先を変えない。"""
    handler = StreamHandler()
    handler.is_superseded = is_superseded
    handler.use_terminal_speech = Mock()
    server, base_url = _start_server(handler)
    request = Request(
        base_url + "/api/terminal/turn",
        data="天気は".encode(),
        headers={
            "Authorization": "Bearer secret",
            "Content-Type": "text/plain",
            "X-Argos-Turn-Id": TURN_ID,
            "X-Argos-Notice-Listener": "1",
            "X-Argos-Wakeword": "1",
            "X-Argos-Started-Ms-Ago": "17500",
            "X-Argos-Ended-Ms-Ago": "15000",
        },
    )
    try:
        if is_superseded:
            with pytest.raises(HTTPError) as rejected:
                urlopen(request, timeout=5)
            assert rejected.value.code == 409
        else:
            with urlopen(request, timeout=5) as response:
                assert "送り直し" in response.read().decode()
    finally:
        server.stop()
    assert handler.use_terminal_speech.call_count == (0 if is_superseded else 1)
    assert handler.turn_ids.claim(TURN_ID) is is_superseded
    assert handler.spoken_period == (17.5, 15.0)


@pytest.mark.parametrize("period", [{}, {"X-Argos-Started-Ms-Ago": "-1", "X-Argos-Ended-Ms-Ago": "0"}])
def test_resent_wakeword_call_without_a_period_is_answered(period):
    """話した時刻が分からない送り直しは、別の呼びかけかもしれないため捨てない。"""
    handler = StreamHandler()
    handler.is_superseded = True
    server, base_url = _start_server(handler)
    headers = {"Authorization": "Bearer secret", "Content-Type": "text/plain", "X-Argos-Wakeword": "1", **period}
    try:
        with urlopen(Request(base_url + "/api/terminal/turn", data=b"hi", headers=headers), timeout=5) as response:
            assert "送り直し" in response.read().decode()
    finally:
        server.stop()


def test_stream_requires_token_and_handler():
    """トークンが違えば切り替えずに 401、端末 API の口がなければ 503 を返す。"""
    for handler, token, status in ((StreamHandler(), "wrong", 401), (None, "secret", 503)):
        server, base_url = _start_server(handler)
        try:
            with pytest.raises(HTTPError) as exc:
                _request(base_url + "/api/terminal/stream", token=token)
            assert exc.value.code == status
            with pytest.raises(InvalidHandshake):
                connect(_ws_url(base_url), additional_headers={"Authorization": f"Bearer {token}"})
        finally:
            server.stop()


def test_resent_turn_with_claimed_id_is_rejected():
    """送り直しの発話 ID が受け取り済みなら 409、形が不正なら 400 を返す。"""
    handler = StreamHandler()
    handler.claim_turn_id(TURN_ID)
    server, base_url = _start_server(handler)
    try:
        for turn_id, status in ((TURN_ID, 409), ("bad id", 400)):
            with pytest.raises(HTTPError) as exc:
                _resend(base_url, turn_id)
            assert exc.value.code == status
        with _resend(base_url, "another-id") as response:
            assert response.status == 200
    finally:
        server.stop()


def _resend(base_url: str, turn_id: str):
    """発話 ID を付けて POST /api/terminal/turn で送り直す。"""
    from urllib.request import Request, urlopen

    request = Request(
        base_url + "/api/terminal/turn",
        data="こんにちは".encode(),
        method="POST",
        headers={"Authorization": "Bearer secret", "Content-Type": "text/plain", "X-Argos-Turn-Id": turn_id},
    )
    return urlopen(request, timeout=5)


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (b"binary", "最初に start を送ってください"),
        ("{bad", "start を JSON として読めません"),
        (json.dumps({"type": "end"}), "最初に start を送ってください"),
        (json.dumps({"type": "start", "turn_id": TURN_ID, "name": "作業"}), "スロット名とproviderは両方指定してください"),
    ],
)
def test_parse_start_rejects_invalid_messages(message, reason):
    """start の形が合わなければ、理由を付けて拒む。"""
    with pytest.raises(StartError, match=reason):
        parse_start(message)


def test_parse_start_defaults():
    """スロットと音声の形式は省略できる。"""
    start = parse_start(_start())
    assert (start.turn_id, start.slot, start.wants_opus) == (TURN_ID, ("", ""), False)


def test_stream_times_out_without_start(monkeypatch):
    """start が届かなければ閉じる。"""
    monkeypatch.setattr(terminal_stream_endpoint, "START_TIMEOUT_SECONDS", 0.2)
    handler = StreamHandler()
    server, base_url = _start_server(handler)
    try:
        with connect(_ws_url(base_url), additional_headers={"Authorization": "Bearer secret"}) as ws:
            assert _events(ws) == []
    finally:
        server.stop()
    assert handler.turns == []


# --- ARGOS 本体側の発話（TerminalStreamTurn） ---


class FakeUtterance:
    """stt-gateway の発話の偽物。"""

    def __init__(self, transcript: str | Exception = "こんにちは", ack: str | None = "やってみるね。") -> None:
        """文字起こしと最初の返事を決める。"""
        self.transcript = transcript
        self.ack = ack
        self.packets: list[tuple[bytes, float]] = []
        self.closed = False
        self.failed = False

    def feed_packet(self, packet: bytes, duration_ms: float) -> None:
        """受け取ったパケットを記録する。"""
        self.packets.append((packet, duration_ms))

    def finish(self) -> str:
        """文字起こしを返す。例外なら送出する。"""
        if isinstance(self.transcript, Exception):
            raise self.transcript
        return self.transcript

    def wait_ack(self, timeout: float) -> str | None:
        """最初の返事を返す。"""
        return self.ack

    def close(self) -> None:
        """閉じたことを記録する。"""
        self.closed = True


class Ports:
    """TerminalStreamTurn に渡す機能の偽物。"""

    def __init__(self, utterance: FakeUtterance | None) -> None:
        """呼ばれたことを記録する入れ物を用意する。"""
        self.utterance = utterance
        self.statuses: list[str] = []
        self.turns: list[tuple[str, str | None]] = []
        self.on_backchannel: Callable[[str, int], None] | None = None
        self.turn_ids = TerminalTurnIds()

    def build(self) -> TerminalStreamPorts:
        """TerminalStreamPorts を作る。"""

        def open_stt(on_backchannel):
            self.on_backchannel = on_backchannel
            return self.utterance

        def run_turn(transcript, first_reply):
            self.turns.append((transcript, first_reply() if first_reply else None))
            yield {"event": "transcript", "text": transcript}
            yield {"event": "done", "text": "やあ"}

        return TerminalStreamPorts(
            open_stt=open_stt,
            backchannel_audio=lambda text: b"wav:" + text.encode() if text != "見送り" else None,
            run_turn=run_turn,
            claim_turn=self.turn_ids.claim,
            show_status=lambda code: self.statuses.append(code),
            finish_status=lambda: self.statuses.append("finished"),
            ack_timeout_seconds=1.5,
        )


def _turn(ports: Ports, sent: list[dict[str, object]] | None = None) -> TerminalStreamTurn:
    """発話を作る。"""
    return TerminalStreamTurn(ports.build(), TURN_ID, (sent if sent is not None else []).append)


def test_turn_streams_with_backchannel_and_first_reply():
    """録音中を出し、相槌を音声にして送り、文字起こしと最初の返事で端末ターンへ渡す。"""
    ports, sent = Ports(FakeUtterance()), []
    turn = _turn(ports, sent)
    assert turn.start()
    turn.feed(b"opus")
    ports.on_backchannel("うん", 1200)
    ports.on_backchannel("見送り", 1500)
    events = list(turn.finish())
    ports.on_backchannel("おそい", 3000)
    assert ports.utterance.packets == [(b"opus", 20)]
    assert sent == [{
        "event": "backchannel", "text": "うん", "offset_ms": 1200, "format": "wav",
        "data": base64.b64encode("wav:うん".encode()).decode(),
    }]
    assert ports.turns == [("こんにちは", "やってみるね。")]
    assert [event["event"] for event in events] == ["transcript", "done"]
    assert ports.statuses == ["listening", "transcribing", "finished"]
    assert ports.utterance.closed


def test_turn_reports_unavailable_empty_and_duplicate():
    """使えない・文字起こしを得られない・空・受け取り済みでは、エージェントへ渡さない。"""
    assert _turn(Ports(None)).start() is False
    assert next(iter(_turn(Ports(None)).finish()))["code"] == "stt_unavailable"

    failing = Ports(FakeUtterance(SttStreamError("切れた")))
    turn = _turn(failing)
    turn.start()
    assert next(iter(turn.finish()))["code"] == "stt_unavailable"

    empty = Ports(FakeUtterance(""))
    turn = _turn(empty)
    turn.start()
    assert list(turn.finish()) == [{"event": "error", "message": "音声を認識できませんでした"}]

    duplicate = Ports(FakeUtterance())
    duplicate.turn_ids.claim(TURN_ID)
    turn = _turn(duplicate)
    turn.start()
    assert next(iter(turn.finish()))["code"] == "duplicate"
    assert failing.turns == empty.turns == duplicate.turns == []


def test_turn_cancel_restores_status_and_skips_first_reply_when_failed():
    """取り消しは状態を戻す。失敗した発話では最初の返事を待たない。"""
    ports = Ports(FakeUtterance())
    turn = _turn(ports)
    turn.start()
    turn.cancel()
    turn.feed(b"late")
    assert ports.statuses == ["listening", "finished"]
    assert ports.utterance.closed and ports.utterance.packets == []

    failed = Ports(FakeUtterance())
    failed.utterance.failed = True
    turn = _turn(failed)
    turn.start()
    list(turn.finish())
    assert failed.turns == [("こんにちは", None)]


def test_turn_ids_remember_recent_ids():
    """受け取り済みの発話 ID は、直近の件数だけ覚える。"""
    ids = TerminalTurnIds(limit=2)
    assert ids.claim("a") and ids.claim("b") and not ids.claim("a")
    assert ids.claim("c")
    assert ids.claim("a")


def test_only_wav_audio_events_are_encoded_to_opus(monkeypatch):
    """音声を持たないイベントは ffmpeg に渡さず、そのまま返す。"""
    from argos.services.dashboard.terminal_events import encode_audio_event_to_opus

    def must_not_encode(wav: bytes) -> bytes:
        raise AssertionError("音声のないイベントを変換しようとしました")

    monkeypatch.setattr("argos.services.dashboard.terminal_events.encode_wav_to_opus", must_not_encode)
    for event in (
        {"event": "text", "delta": "やあ"},
        {"event": "progress", "text": "見てみるね", "format": "wav", "url": "/api/terminal/progress-audio/x.wav"},
        {"event": "audio", "format": "opus", "data": "b2dn"},
        {"event": "done", "text": "どうも"},
    ):
        assert encode_audio_event_to_opus(event) is event
