"""ミュート中は、スマホのアプリ（通知を受け取れる端末）へ声を返さないことのテスト。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from urllib.request import Request, urlopen

from test_terminal_api import FakeTerminalHandler, _read_sse_events
from test_terminal_stream import TURN_ID, StreamHandler
from websockets.sync.client import connect

from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.terminal_events import is_voice_event

LISTENER = {"X-Argos-Notice-Listener": "1"}
TURN_EVENTS: list[dict[str, object]] = [
    {"event": "transcript", "text": "こんにちは"},
    {"event": "progress", "text": "調べてるよ", "format": "wav", "url": "/api/terminal/progress-audio/a.wav"},
    {"event": "text", "delta": "やあ"},
    {"event": "audio", "seq": 0, "format": "wav", "data": "d2F2"},
    {"event": "done", "text": "やあ"},
]


def _start(handler: object, state: DashboardState) -> tuple[DashboardServer, str]:
    """ミュートの状態を外から変えられるように、状態を渡してサーバーを起動する。"""
    server = DashboardServer(state, DashboardServerConfig("127.0.0.1", 0, "secret"), DashboardHandlers(terminal=handler))
    server.start()
    return server, f"http://{server.address[0]}:{server.address[1]}"


def _post(url: str, body: bytes, headers: dict[str, str], content_type: str = "text/plain") -> list[tuple[str, dict[str, object]]]:
    """端末 API へ POST し、SSE のイベントを返す。"""
    request = Request(url, data=body, method="POST", headers={"Authorization": "Bearer secret", "Content-Type": content_type, **headers})
    with urlopen(request, timeout=3) as response:
        return _read_sse_events(response)


def _names(events: list[tuple[str, dict[str, object]]]) -> list[str]:
    """イベント名の並びを返す。"""
    return [name for name, _ in events]


class MutingHandler(FakeTerminalHandler):
    """応答の途中でダッシュボードがミュートされる端末ハンドラ。"""

    def __init__(self, state: DashboardState) -> None:
        """途中でミュートにする表示状態を持つ。"""
        super().__init__([])
        self._state = state

    def process_turn(self, wav_bytes=None, *, text=None, want_audio=True, slot_name="", slot_provider="") -> Iterator[dict[str, object]]:
        """1文目の声のあとでミュートし、2文目の声も返す。"""
        self.want_audio = want_audio
        yield {"event": "audio", "seq": 0, "format": "wav", "data": "MQ=="}
        self._state.set_audio_muted(True)
        yield {"event": "text", "delta": "続き"}
        yield {"event": "audio", "seq": 1, "format": "wav", "data": "Mg=="}
        yield {"event": "done", "text": "続き"}


def test_state_reports_muted():
    """表示状態はミュート中かを返す。"""
    state = DashboardState()
    assert not state.is_audio_muted()
    state.set_audio_muted(True)
    assert state.is_audio_muted()


def test_voice_events_are_audio_backchannel_and_progress():
    """声を鳴らすためだけのイベントを見分ける。文のイベントは声ではない。"""
    assert [is_voice_event({"event": name}) for name in ("audio", "backchannel", "progress", "text", "done", "notice")] == [
        True, True, True, False, False, False,
    ]


def test_muted_app_turn_gets_text_only():
    """ミュート中のアプリからのターンは、声を作らせず、声のイベントも送らない。"""
    state = DashboardState()
    state.set_audio_muted(True)
    handler = FakeTerminalHandler(TURN_EVENTS)
    server, base_url = _start(handler, state)
    try:
        events = _post(base_url + "/api/terminal/turn", "やあ".encode(), LISTENER)
    finally:
        server.stop()
    assert handler.want_audio is False
    assert _names(events) == ["transcript", "text", "done"]


def test_muted_turn_from_other_terminal_keeps_voice():
    """アプリ以外の端末やブラウザは、ミュート中でもこれまでどおり声を受け取る。"""
    state = DashboardState()
    state.set_audio_muted(True)
    handler = FakeTerminalHandler(TURN_EVENTS)
    server, base_url = _start(handler, state)
    try:
        events = _post(base_url + "/api/terminal/turn", "やあ".encode(), {})
    finally:
        server.stop()
    assert handler.want_audio is True
    assert _names(events) == ["transcript", "progress", "text", "audio", "done"]


def test_unmuted_app_turn_keeps_voice():
    """ミュートしていなければ、アプリにも声を返す。"""
    handler = FakeTerminalHandler(TURN_EVENTS)
    server, base_url = _start(handler, DashboardState())
    try:
        events = _post(base_url + "/api/terminal/turn", "やあ".encode(), LISTENER)
    finally:
        server.stop()
    assert handler.want_audio is True
    assert "audio" in _names(events)


def test_mute_during_reply_stops_later_voice_but_keeps_text():
    """応答の途中でミュートしたら、そこから先の声だけを止め、文は最後まで送る。"""
    state = DashboardState()
    handler = MutingHandler(state)
    server, base_url = _start(handler, state)
    try:
        events = _post(base_url + "/api/terminal/turn", "やあ".encode(), LISTENER)
    finally:
        server.stop()
    assert handler.want_audio is True
    assert [(name, data.get("seq")) for name, data in events] == [("audio", 0), ("text", None), ("done", None)]


def test_muted_app_slot_switch_asks_for_text_only():
    """ミュート中のアプリのスロット切り替えでは、未読応答に声を付けさせない。"""
    state = DashboardState()
    state.set_audio_muted(True)
    handler = FakeTerminalHandler([])
    server, base_url = _start(handler, state)
    try:
        _post(base_url + "/api/terminal/slots/next", b"", {**LISTENER, "Accept": "text/event-stream, audio/*"})
        body = json.dumps({"name": "作業", "provider": "codex", "receive_unread": True}).encode()
        _post(base_url + "/api/terminal/slots/select", body, {**LISTENER, "Accept": "text/event-stream, audio/*"}, "application/json")
    finally:
        server.stop()
    assert handler.switch_request == (True, False)
    assert handler.select_request == ("作業", "codex", False)


def test_muted_app_stream_drops_backchannel_and_voice():
    """ミュート中のアプリの押している間の会話でも、相槌と応答の声を送らない。"""
    state = DashboardState()
    state.set_audio_muted(True)
    handler = StreamHandler()
    server, base_url = _start(handler, state)
    try:
        url = base_url.replace("http://", "ws://") + "/api/terminal/stream"
        with connect(url, additional_headers={"Authorization": "Bearer secret", **LISTENER}) as ws:
            ws.send(json.dumps({"type": "start", "turn_id": TURN_ID}))
            ws.send(json.dumps({"type": "end"}))
            names = [json.loads(message)["event"] for message in ws]
    finally:
        server.stop()
    assert names == ["started", "transcript", "done"]
