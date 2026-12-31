"""PiZero端末API（Terminal API）と関連処理のテスト。"""

import base64
import json
import queue
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.client import HTTPResponse
from typing import cast
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest
from test_app import _patch_app, _settings

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.core.app import ArgosApp
from argos.core.terminal_turn_request import TurnRequest, TurnTarget
from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
)
from argos.services.dashboard.state import DashboardState


def _process_turn(app, wav_bytes=None, **options):
    """端末のターンを、TurnRequest を組み立てて進める。"""
    return app._terminal_turns.run(TurnRequest(wav_bytes, **options))



def _read_sse_events(response):
    """SSEレスポンスをイベント名とJSONデータのリストへ変換する。"""
    events = []
    event_name = "message"
    for raw in response:
        line = raw.decode("utf-8").rstrip("\n")
        if line.startswith("event: "):
            event_name = line[len("event: ") :]
        elif line.startswith("data: "):
            events.append((event_name, json.loads(line[len("data: ") :])))
            event_name = "message"
    return events


class FakeTerminalHandler:
    """DashboardServerへ渡す端末ハンドラのテスト用スタブ。"""

    def __init__(self, turn_events: list[dict[str, object]]) -> None:
        """process_turnで返すイベント列を保持する。"""
        self._turn_events = turn_events
        self.progress_audio_assets = {}
        self.received_wav = None
        self.received_text = None
        self.want_audio = None
        self.slot_name = ""
        self.slot_provider = ""

    def list_slots(self):
        return {"slots": [{"name": "作業", "provider": "codex", "active": True}], "current": {"name": "作業", "provider": "codex"}}

    def next_slot(self, *, keeps_unread=False):
        self.keeps_unread = keeps_unread
        return {"slots": [{"name": "次", "provider": "antigravity", "active": True}], "current": {"name": "次", "provider": "antigravity"}}

    def previous_slot(self, *, keeps_unread=False):
        self.keeps_unread = keeps_unread
        return {"slots": [{"name": "前", "provider": "claude", "active": True}], "current": {"name": "前", "provider": "claude"}}

    def switch_slot_events(self, is_next, want_audio):
        """切替の案内をイベントで返し、受け取った引数を残す。"""
        self.switch_request = (is_next, want_audio)
        name = "次" if is_next else "前"
        yield {"event": "slot", "text": f"{name}に切り替えました", "current": {"name": name}}
        yield {"event": "done", "text": ""}

    def select_slot_events(self, name, provider, want_audio):
        """選んだスロットと未読応答をイベントで返し、受け取った引数を残す。"""
        self.select_request = (name, provider, want_audio)
        yield {"event": "slot", "text": "", "current": {"name": name, "provider": provider}}
        yield {"event": "done", "text": "未読です。"}

    def use_terminal_speech(self):
        """通知を受け取れる端末からの操作を数える。"""
        self.terminal_speech_uses = getattr(self, "terminal_speech_uses", 0) + 1

    def subscribe_notices(self, last_notice_id=None):
        """用意した知らせを1件入れた受け口を返し、受け取った番号を残す。"""
        self.last_notice_id = last_notice_id
        self.notices = queue.Queue()
        self.notices.put({"event": "notice", "text": "作業の応答が終わったよ。", "format": "wav", "data": "UklGRg=="})
        return self.notices

    def unsubscribe_notices(self, listener):
        """外された受け口を残す。"""
        self.unsubscribed = listener

    def select_slot(self, name, provider, *, keeps_unread=False):
        self.keeps_unread = keeps_unread
        if name == "なし":
            raise ValueError("エージェントスロットが見つかりません")
        return {"slots": [{"name": name, "provider": provider, "active": True}], "current": {"name": name, "provider": provider}}

    def slot_history(self, name, provider):
        """指定スロットの履歴を返す。"""
        if name == "なし":
            raise ValueError("エージェントスロットが見つかりません")
        return {"messages": [{"role": "assistant", "text": f"{name}:{provider}"}]}

    def progress_audio(self, asset_id):
        """登録済みの進捗音声を返す。"""
        return self.progress_audio_assets.get(asset_id)

    def process_assist_turn(self, wav_bytes, text, want_audio, slot):
        """ARGOS への話しかけとして受け取った入力を残し、用意したイベントを返す。"""
        self.assist_request = (wav_bytes, text, want_audio, slot)
        yield from self._turn_events

    def relay_turn(self, text, slot_name, slot_provider):
        """チャットから届いた相談を残し、用意したイベントを返す。"""
        self.relay_request = (text, slot_name, slot_provider)
        yield from self._turn_events

    def process_turn(
        self,
        wav_bytes=None,
        *,
        text=None,
        want_audio=True,
        slot_name="",
        slot_provider="",
    ):
        self.received_wav = wav_bytes
        self.received_text = text
        self.want_audio = want_audio
        self.slot_name = slot_name
        self.slot_provider = slot_provider
        yield from self._turn_events

    def process_called_turn(self, wav_bytes, text, want_audio, slot):
        """呼びかけの発話も、受け取った引数を残して同じイベントを返す。"""
        self.called_turn = True
        return self.process_turn(wav_bytes, text=text, want_audio=want_audio, slot_name=slot[0], slot_provider=slot[1])

    def observe_turn(self, text, want_audio, slot_name, slot_provider):
        """送信済み入力の回答はないものとして、受け取った引数だけを残す。"""
        self.observe_request = (text, want_audio, slot_name, slot_provider)
        yield {"event": "done", "text": ""}

    def background_turn(self, event_id, want_audio, slot_name, slot_provider):
        """子の回答はないものとして、受け取った引数だけを残す。"""
        self.background_request = (event_id, want_audio, slot_name, slot_provider)
        yield {"event": "done", "text": ""}

    def claim_turn_id(self, turn_id):
        """発話 ID はいつも新しいものとして受け取る。"""
        return True

    def open_called_turn(self, turn_id, slot, send_event, on_accepted):
        """呼びかけの発話を作り、端末が答えると決める。"""
        self.called_turns = getattr(self, "called_turns", 0) + 1
        turn = self.open_stream_turn(turn_id, slot, send_event)
        on_accepted()
        return turn

    def is_resent_call_superseded(self, started_seconds_ago, ended_seconds_ago):
        """決めておいた、母艦に譲るかの答えを返す。"""
        self.spoken_period = (started_seconds_ago, ended_seconds_ago)
        return getattr(self, "is_superseded", False)

    def open_stream_turn(self, turn_id, slot, send_event):
        """ストリーミングは使わないテスト用なので、呼ばれたら失敗させる。"""
        raise AssertionError("ストリーミングの発話は使わないテストです")

    def console_request(self, command):
        """端末表示の接続はないものとして扱う。"""
        raise KeyError(command)

    def close_console(self):
        """閉じた回数を数える。"""
        self.console_closes = getattr(self, "console_closes", 0) + 1


def _start_server(handler: object, token: str = "secret") -> tuple[DashboardServer, str]:
    """端末ハンドラ付きのDashboardServerを起動しベースURLを返す。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, token), DashboardHandlers(terminal=handler))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    return server, base_url


def _request(url: str, method: str = "GET", body: bytes | None = None, token: str = "secret", content_type: str = "application/json", accept: str = "") -> HTTPResponse:
    """Terminal APIへHTTPリクエストを送りレスポンスを返す。"""
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None and content_type:
        headers["Content-Type"] = content_type
    if accept:
        headers["Accept"] = accept
    return cast(HTTPResponse, urlopen(Request(url, data=body, headers=headers, method=method), timeout=3))


def _configure_deferred_runner_delivery(
    app: ArgosApp,
    monkeypatch: pytest.MonkeyPatch,
    job_id: str,
) -> list[str]:
    """別スレッドのRunner完了通知と配信確認をテスト用に接続する。"""
    delivered_jobs: list[str] = []
    completion_callback: Callable[[str], None] | None = None

    @contextmanager
    def response_target(
        target: str,
        terminal_completion: Callable[[str], None] | None = None,
    ) -> Iterator[None]:
        """端末完了通知をRunnerクライアント同様に保持する。"""
        nonlocal completion_callback
        assert target == "terminal"
        completion_callback = terminal_completion
        yield

    def agent_response(_prompt: str) -> Iterator[str]:
        """回答後にRunnerジョブの完了を通知する。"""
        yield "完成回答"
        assert completion_callback is not None
        completion_callback(job_id)

    monkeypatch.setattr(app._agent, "response_target", response_target, raising=False)
    monkeypatch.setattr(app._agent, "ask_stream", agent_response)
    monkeypatch.setattr(app._agent, "mark_delivered", delivered_jobs.append, raising=False)
    return delivered_jobs


# --- DashboardServer 端末エンドポイント ---


def test_terminal_slots_requires_token():
    """スロット一覧APIはBearer認証を必須にする。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with pytest.raises(HTTPError) as exc:
            _request(base_url + "/api/terminal/slots", token="")
        assert exc.value.code == 401
    finally:
        server.stop()


def test_terminal_slots_returns_current():
    """スロット一覧APIは現在スロットを返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots") as response:
            payload = json.loads(response.read())
        assert payload["current"]["name"] == "作業"
        assert payload["slots"][0]["active"] is True
    finally:
        server.stop()


def test_terminal_history_returns_selected_slot_messages():
    """履歴APIは指定スロットの会話をBearer認証付きで返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        query = urlencode({"name": "作業", "provider": "codex"})
        with _request(base_url + f"/api/terminal/history?{query}") as response:
            payload = json.loads(response.read())
        assert payload["messages"] == [{"role": "assistant", "text": "作業:codex"}]
    finally:
        server.stop()


def test_terminal_progress_audio_is_private_and_immutable():
    """進捗音声はBearer認証し、内容ハッシュURLへ長期キャッシュ指定を返す。"""
    asset_id = "a" * 64
    handler = FakeTerminalHandler([])
    handler.progress_audio_assets[asset_id] = b"RIFF-WAV"
    server, base_url = _start_server(handler)
    audio_url = f"{base_url}/api/terminal/progress-audio/{asset_id}.wav"
    try:
        with _request(audio_url) as response:
            assert response.read() == b"RIFF-WAV"
            assert response.headers["Content-Type"] == "audio/wav"
            assert response.headers["Cache-Control"] == "private, max-age=31536000, immutable"
            assert response.headers["ETag"] == f'"{asset_id}"'
        with pytest.raises(HTTPError) as unauthorized:
            _request(audio_url, token="")
        assert unauthorized.value.code == 401
        with pytest.raises(HTTPError) as invalid:
            _request(base_url + "/api/terminal/progress-audio/invalid.wav")
        assert invalid.value.code == 404
        with pytest.raises(HTTPError) as missing:
            _request(base_url + f"/api/terminal/progress-audio/{'f' * 64}.wav")
        assert missing.value.code == 404
    finally:
        server.stop()


def test_terminal_progress_audio_supports_etag_revalidation():
    """同一進捗音声の再検証には本文なしの304を返す。"""
    asset_id = "b" * 64
    handler = FakeTerminalHandler([])
    handler.progress_audio_assets[asset_id] = b"RIFF-WAV"
    server, base_url = _start_server(handler)
    request = Request(
        f"{base_url}/api/terminal/progress-audio/{asset_id}.wav",
        headers={"Authorization": "Bearer secret", "If-None-Match": f'"{asset_id}"'},
    )
    try:
        with pytest.raises(HTTPError) as not_modified:
            urlopen(request, timeout=3)
        assert not_modified.value.code == 304
        assert not_modified.value.headers["Cache-Control"] == "private, max-age=31536000, immutable"
    finally:
        server.stop()


def test_terminal_next_slot_cycles():
    """スロット巡回APIは切替後のスロットを返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots/next", method="POST", body=b"") as response:
            payload = json.loads(response.read())
        assert payload["current"]["name"] == "次"
    finally:
        server.stop()


def test_terminal_previous_slot_cycles_backward():
    """前スロットAPIは切替後のスロットを返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots/previous", method="POST", body=b"") as response:
            payload = json.loads(response.read())
        assert payload["current"]["name"] == "前"
    finally:
        server.stop()


@pytest.mark.parametrize("path", ["next", "previous", "select"])
def test_terminal_slot_switch_can_keep_unread(path):
    """unread=keep を付けたときだけ、未読応答を鳴らさずに残すよう頼む。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    body = json.dumps({"name": "調査", "provider": "claude"}).encode()
    try:
        for query, expected in (("?unread=keep", True), ("", False)):
            with _request(f"{base_url}/api/terminal/slots/{path}{query}", method="POST", body=body) as response:
                assert response.status == 200
            assert handler.keeps_unread is expected
    finally:
        server.stop()


def test_terminal_slot_switch_streams_announcement_when_sse_is_accepted():
    """SSEを求めた切替は、案内のイベントを返す。音声の要否はAcceptで決める。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots/previous", method="POST", body=b"", accept="text/event-stream, audio/*") as response:
            assert response.headers["Content-Type"].startswith("text/event-stream")
            events = _read_sse_events(response)
        assert [name for name, _ in events] == ["slot", "done"]
        assert events[0][1]["text"] == "前に切り替えました"
        assert handler.switch_request == (False, True)
        with _request(base_url + "/api/terminal/slots/next", method="POST", body=b"", accept="text/event-stream") as response:
            _read_sse_events(response)
        assert handler.switch_request == (True, False)
    finally:
        server.stop()


def test_terminal_slot_switch_reports_failure_as_error_event():
    """切替の途中で失敗したら、errorイベントで知らせる。"""
    handler = FakeTerminalHandler([])

    def failing(is_next, want_audio):
        raise RuntimeError("合成できない")

    handler.switch_slot_events = failing
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots/next", method="POST", body=b"", accept="text/event-stream") as response:
            events = _read_sse_events(response)
        assert events == [("error", {"event": "error", "message": "内部エラー"})]
    finally:
        server.stop()


def test_terminal_notices_stream_events_and_keepalive(monkeypatch):
    """通知ストリームは、知らせと生存確認を送り、切れたら受け口を外す。"""
    monkeypatch.setattr("argos.services.dashboard.terminal_routes.NOTICE_KEEPALIVE_SECONDS", 0.05)
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        response = _request(base_url + "/api/terminal/notices", accept="text/event-stream")
        lines = [response.readline().decode("utf-8").rstrip("\n") for _ in range(7)]
        response.close()
        assert lines[:2] == ["event: ready", "data: {}"]
        assert lines[3] == "event: notice"
        assert json.loads(lines[4][len("data: "):])["text"] == "作業の応答が終わったよ。"
        assert lines[6] == ": keepalive"
        deadline = time.monotonic() + 2
        while not hasattr(handler, "unsubscribed") and time.monotonic() < deadline:
            time.sleep(0.05)
        assert handler.unsubscribed is handler.notices
    finally:
        server.stop()


@pytest.mark.parametrize(("last_event_id", "expected"), [("41", 41), ("不明".encode().hex() + "x", None), ("", None)])
def test_terminal_notices_continue_from_last_event_id(last_event_id, expected):
    """知らせの番号をSSEのidで送り、Last-Event-IDで伝えられた番号を続きの起点にする。番号でなければ無視する。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        request = Request(
            base_url + "/api/terminal/notices",
            headers={"Authorization": "Bearer secret", "Last-Event-ID": last_event_id},
        )
        with urlopen(request, timeout=3) as response:
            for _ in range(3):
                response.readline()
            handler.notices.put({"event": "notice", "text": "次", "id": 42})
            lines = [response.readline().decode("utf-8").rstrip("\n") for _ in range(6)]
        assert lines[3:5] == ["id: 42", "event: notice"]
        assert handler.last_notice_id == expected
    finally:
        server.stop()


def test_terminal_notices_require_token_and_handler():
    """通知ストリームはトークンが必要で、端末APIが無効なら503を返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with pytest.raises(HTTPError) as unauthorized:
            _request(base_url + "/api/terminal/notices", token="")
        assert unauthorized.value.code == 401
    finally:
        server.stop()
    server, base_url = _start_server(None)
    try:
        with pytest.raises(HTTPError) as unavailable:
            _request(base_url + "/api/terminal/notices")
        assert unavailable.value.code == 503
    finally:
        server.stop()


def test_notice_listener_header_routes_speech_to_terminal():
    """X-Argos-Notice-Listener を付けた音声の操作だけ、鳴らす先を端末にする。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/slots/next", method="POST", body=b"") as response:
            response.read()
        assert not hasattr(handler, "terminal_speech_uses")
        request = Request(
            base_url + "/api/terminal/slots/next",
            data=b"",
            method="POST",
            headers={"Authorization": "Bearer secret", "X-Argos-Notice-Listener": "1"},
        )
        with urlopen(request, timeout=3) as response:
            response.read()
        assert handler.terminal_speech_uses == 1
    finally:
        server.stop()


def test_terminal_select_slot_by_name_and_provider():
    """スロット選択APIは名前とproviderを指定して切り替える。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        body = json.dumps({"name": "調査", "provider": "claude"}).encode()
        with _request(base_url + "/api/terminal/slots/select", method="POST", body=body) as response:
            payload = json.loads(response.read())
        assert payload["current"] == {"name": "調査", "provider": "claude"}
    finally:
        server.stop()


def test_terminal_select_slot_rejects_unknown_slot():
    """存在しないスロットの選択は400を返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        body = json.dumps({"name": "なし", "provider": "codex"}).encode()
        with pytest.raises(HTTPError) as exc:
            _request(base_url + "/api/terminal/slots/select", method="POST", body=body)
        assert exc.value.code == 400
    finally:
        server.stop()


def test_terminal_turn_streams_sse_events():
    """ターンAPIはWAVを受け取りSSEでイベントを返す。"""
    turn_events = [
        {"event": "transcript", "text": "こんにちは"},
        {"event": "text", "delta": "応答"},
        {"event": "audio", "seq": 0, "format": "wav", "data": base64.b64encode(b"WAV").decode("ascii")},
        {"event": "done", "text": "応答"},
    ]
    handler = FakeTerminalHandler(turn_events)
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/turn", method="POST", body=b"RIFFDATA", content_type="audio/wav") as response:
            events = _read_sse_events(response)
        assert handler.received_wav == b"RIFFDATA"
        names = [name for name, _ in events]
        assert names == ["transcript", "text", "audio", "done"]
        assert events[0][1]["text"] == "こんにちは"
        assert base64.b64decode(events[2][1]["data"]) == b"WAV"
    finally:
        server.stop()


def test_terminal_assist_turn_accepts_audio_with_slot():
    """input_mode=assist は、声でも文字でも、スロットを添えた ARGOS への話しかけとして渡す。"""
    handler = FakeTerminalHandler([{"event": "done", "text": "了解"}])
    server, base_url = _start_server(handler)
    try:
        query = urlencode({"name": "調査", "provider": "codex", "input_mode": "assist"})
        with _request(
            base_url + f"/api/terminal/turn?{query}", method="POST", body=b"RIFFDATA", content_type="audio/wav", accept="text/event-stream"
        ) as response:
            assert _read_sse_events(response)[-1][0] == "done"
        assert handler.assist_request == (b"RIFFDATA", None, False, ("調査", "codex"))
    finally:
        server.stop()


def test_terminal_turn_targets_explicit_slot_without_changing_legacy_body():
    """任意指定されたスロットを同じターンAPIからハンドラへ渡す。"""
    handler = FakeTerminalHandler([{"event": "done", "text": "了解"}])
    server, base_url = _start_server(handler)
    try:
        query = urlencode({"name": "調査", "provider": "codex"})
        with _request(
            base_url + f"/api/terminal/turn?{query}",
            method="POST",
            body="確認".encode(),
            content_type="text/plain; charset=utf-8",
            accept="text/event-stream",
        ) as response:
            assert _read_sse_events(response)[-1][0] == "done"
        assert handler.received_text == "確認"
        assert handler.slot_name == "調査"
        assert handler.slot_provider == "codex"
    finally:
        server.stop()


def test_terminal_turn_rejects_empty_body():
    """ターンAPIは空ボディを拒否する。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with pytest.raises(HTTPError) as exc:
            _request(base_url + "/api/terminal/turn", method="POST", body=b"", content_type="audio/wav")
        assert exc.value.code == 400
    finally:
        server.stop()


def test_terminal_endpoints_disabled_without_handler():
    """端末ハンドラ未設定なら503を返す。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        with pytest.raises(HTTPError) as exc:
            _request(base_url + "/api/terminal/slots")
        assert exc.value.code == 503
    finally:
        server.stop()


# --- ArgosApp 端末ターン処理 ---


def test_terminal_turn_accepts_text_and_requests_text_response():
    """テキスト入力と文字回答指定を端末ハンドラへ渡す。"""
    handler = FakeTerminalHandler([{"event": "done", "text": "了解"}])
    server, base_url = _start_server(handler)
    try:
        with _request(
            base_url + "/api/terminal/turn",
            method="POST",
            body="こんにちは".encode(),
            content_type="text/plain; charset=utf-8",
            accept="text/event-stream",
        ) as response:
            assert _read_sse_events(response)[-1][0] == "done"
        assert handler.received_wav is None
        assert handler.received_text == "こんにちは"
        assert handler.want_audio is False
    finally:
        server.stop()


def test_terminal_turn_rejects_unsupported_content_type():
    """未対応の入力形式は415で拒否する。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with pytest.raises(HTTPError) as exc:
            _request(base_url + "/api/terminal/turn", method="POST", body=b"{}", content_type="application/json")
        assert exc.value.code == 415
    finally:
        server.stop()


def test_app_terminal_process_turn_streams_and_records(monkeypatch):
    """端末ターンがSTT→応答→合成の順にイベントを生成し、ダッシュボードへ記録する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    # 合成部はテキストと音声の両方を返すスタブに差し替える。
    monkeypatch.setattr(
        app._speech,
        "synthesize_response_stream",
        lambda deltas, slot_key="": iter([("text", "".join(deltas)), ("audio", b"WAV")]),
    )
    events = list(_process_turn(app, b"RIFFDATA"))
    names = [e["event"] for e in events]
    assert names == ["transcript", "progress", "text", "audio", "done"]
    assert events[0]["text"] == "こんにちは"  # FakeStt
    assert str(events[1]["url"]).startswith("/api/terminal/progress-audio/")
    assert events[2]["delta"] == "応答"  # FakeCodex.ask_stream の応答差分
    assert base64.b64decode(events[3]["data"]) == b"WAV"
    assert events[3]["seq"] == 0
    # ダッシュボードにユーザ発話と応答が記録される。
    snapshot = app._dashboard_state.snapshot()
    roles = [(m["role"], m["text"]) for m in snapshot["messages"]]
    assert ("user", "こんにちは") in roles
    assert ("assistant", "応答") in roles
    # 端末PTTでキオスク画面のスクリーンセーバーが解除される。
    assert snapshot["display_activity"]["sequence"] >= 1


def test_app_terminal_process_turn_streams_wait_progress(monkeypatch):
    """Web音声ターンは開始案内に加え、最初の回答が遅い間も待機案内URLを返す。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "agent_progress_first_delay_seconds": 0.01,
            "agent_progress_interval_seconds": 10.0,
        }
    )
    app = ArgosApp(settings)
    monkeypatch.setattr(app._acknowledgement, "select_phrase", lambda *_args: "開始案内")
    monkeypatch.setattr("argos.core.terminal_agent_stream.select_progress_wait_phrase", lambda _phrases: "待機案内")
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda text, _slot_key: text.encode())

    def delayed_response(_prompt):
        """最初の待機案内が発火してから回答差分を返す。"""
        time.sleep(0.03)
        yield "応答"

    monkeypatch.setattr(app._agent, "ask_stream", delayed_response)

    events = list(_process_turn(app, b"RIFFDATA"))
    progress_texts = [event["text"] for event in events if event["event"] == "progress"]

    assert progress_texts == ["開始案内", "待機案内"]
    assert events[-1] == {"event": "done", "text": "応答"}


def test_app_terminal_turn_defers_reply_when_slot_is_switched(monkeypatch):
    """返事の途中で別のスロットへ切り替えたら、残りを端末で鳴らさず未読応答に回す。"""
    _patch_app(monkeypatch)
    # 進捗音声を止め、返事の差分を同じスレッドで受け取って、切り替えの時機を決める。
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "agent_progress_voice": False}))

    def switching_response(_prompt):
        """1文目を返した後、利用者がスロットを切り替える。"""
        yield "一文目。"
        app._agent.next_slot()
        yield "二文目。"
        yield "三文目。"

    monkeypatch.setattr(app._agent, "ask_stream", switching_response)

    events = list(_process_turn(app, b"RIFFDATA"))

    audio = [base64.b64decode(str(event["data"])) for event in events if event["event"] == "audio"]
    assert audio == ["正規化:一文目。".encode()]
    assert "".join(str(event["delta"]) for event in events if event["event"] == "text") == "一文目。二文目。三文目。"
    assert events[-1] == {"event": "done", "text": "一文目。二文目。三文目。", "deferred": True}
    assert app._pending_slot_speech.peek("codex\0作業") == "一文目。二文目。三文目。"
    assert app._dashboard_state.has_unread_slot("作業")
    assert app._audio.played == []


def test_app_terminal_turn_skips_wait_progress_after_slot_switch(monkeypatch):
    """考えている間に別のスロットへ切り替えたら、元のスロットの待機案内を鳴らさない。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "agent_progress_first_delay_seconds": 0.01,
            "agent_progress_interval_seconds": 10.0,
        }
    )
    app = ArgosApp(settings)
    monkeypatch.setattr(app._acknowledgement, "select_phrase", lambda *_args: "開始案内")
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda text, _slot_key: text.encode())

    def switched_while_thinking(_prompt):
        """最初の待機案内の前に切り替えられ、返事は後から届く。"""
        app._agent.next_slot()
        time.sleep(0.03)
        yield "応答"

    monkeypatch.setattr(app._agent, "ask_stream", switched_while_thinking)

    events = list(_process_turn(app, b"RIFFDATA"))

    assert [event["text"] for event in events if event["event"] == "progress"] == ["開始案内"]
    assert not [event for event in events if event["event"] == "audio"]
    assert events[-1] == {"event": "done", "text": "応答", "deferred": True}


def test_app_terminal_turn_for_explicit_slot_ignores_slot_switch(monkeypatch):
    """スロットを指定した会話は、選択中のスロットが変わっても最後まで鳴らす。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._terminal_turns._slot_left_check(TurnTarget("作業", "codex", True))() is False
    left = app._terminal_turns._slot_left_check(TurnTarget("作業", "codex", False))
    assert left() is False
    app._agent.next_slot()
    assert left() is True


def test_app_terminal_process_turn_acknowledges_runner_after_done(monkeypatch: pytest.MonkeyPatch) -> None:
    """別スレッドのRunnerジョブはdone送信後にだけ配信済みにする。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    delivered_jobs = _configure_deferred_runner_delivery(app, monkeypatch, "job-long")

    events = list(_process_turn(app, b"RIFFDATA"))

    assert events[-1] == {"event": "done", "text": "完成回答"}
    assert delivered_jobs == ["job-long"]


def test_app_terminal_process_turn_leaves_job_undelivered_when_stream_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """done送信前にSSEが閉じた場合はRunnerジョブを未配信回収へ残す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    delivered_jobs = _configure_deferred_runner_delivery(app, monkeypatch, "job-disconnected")

    turn = _process_turn(app, b"RIFFDATA")
    while next(turn)["event"] != "text":
        pass
    turn.close()
    time.sleep(0.02)

    assert delivered_jobs == []


def test_app_terminal_progress_audio_uses_content_hash_and_lru(monkeypatch):
    """同じ音声は同じURLになり、進捗音声のメモリ保持数は上限内に収まる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.terminal_agent_stream.PROGRESS_AUDIO_ASSET_LIMIT", 2)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda text, _slot_key: text.encode())

    first_event = app._terminal_turns.progress_event("一つ目", "codex\0作業")
    duplicate_event = app._terminal_turns.progress_event("一つ目", "codex\0作業")
    app._terminal_turns.progress_event("二つ目", "codex\0作業")
    app._terminal_turns.progress_event("三つ目", "codex\0作業")

    assert first_event is not None
    assert duplicate_event is not None
    assert first_event["url"] == duplicate_event["url"]
    assert len(app._progress_audio) == 2
    first_asset_id = str(first_event["url"]).removeprefix("/api/terminal/progress-audio/").removesuffix(".wav")
    assert app._progress_audio.get(first_asset_id) is None
    latest_asset_id = next(reversed(app._progress_audio._assets))
    assert app._progress_audio.get(latest_asset_id) == "三つ目".encode()


def test_app_terminal_progress_skips_failed_synthesis(monkeypatch):
    """進捗音声の合成に失敗しても回答ターン自体は継続する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._speech, "synthesize_status_audio", lambda *_args: None)

    events = list(_process_turn(app, b"RIFFDATA"))

    assert all(event["event"] != "progress" for event in events)
    assert events[-1] == {"event": "done", "text": "応答"}


def test_app_terminal_process_turn_handles_empty_agent_stream(monkeypatch):
    """エージェント差分が空でも進捗案内後に空のdoneで終了する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._agent, "ask_stream", lambda _prompt: iter(()))

    events = list(_process_turn(app, b"RIFFDATA"))

    assert events[1]["event"] == "progress"
    assert events[-1] == {"event": "done", "text": ""}


def test_app_terminal_process_text_turn_skips_stt_and_tts(monkeypatch):
    """文字入出力ではSTTとTTSを呼ばず、応答差分を記録する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._transcriber, "transcribe_wav", lambda path: pytest.fail("STTは呼ばない"))
    monkeypatch.setattr(app._speech, "synthesize_response_stream", lambda *args: pytest.fail("TTSは呼ばない"))
    events = list(_process_turn(app, text=" 質問です ", want_audio=False))
    assert [event["event"] for event in events] == ["transcript", "text", "done"]
    assert events[0]["text"] == "質問です"
    assert events[-1]["text"] == "応答"


def test_app_terminal_process_turn_targets_slot_without_selecting(monkeypatch):
    """明示指定ターンは現在選択を変えず対象スロットへ送る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    events = list(
        _process_turn(app, 
            text="対象へ送信",
            want_audio=False,
            slot_name="作業",
            slot_provider="codex",
        )
    )

    assert events[-1] == {"event": "done", "text": "応答"}
    assert app._agent.targeted == [("作業", "codex", "対象へ送信")]
    assert app._agent.current_name == "作業"


def test_app_terminal_process_turn_updates_dashboard_status(monkeypatch):
    """端末ターン中に母艦の状態枠が遷移し、完了で待機へ戻る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(
        app._speech,
        "synthesize_response_stream",
        lambda deltas, slot_key="": iter([("text", "応答"), ("audio", b"WAV")]),
    )
    codes = []
    for _ in _process_turn(app, b"RIFFDATA"):
        codes.append(app._dashboard_state.status_code())
    # 文字起こし中→読み上げ中を経由し、完了で待機(ready)へ戻る。
    assert "transcribing" in codes
    assert "speaking" in codes
    assert app._dashboard_state.status_code() == "ready"


def test_app_terminal_process_turn_empty_transcript(monkeypatch):
    """文字起こしが空ならerrorイベントを返す。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.transcription.Transcriber.transcribe_wav", lambda self, path: "")
    app = ArgosApp(_settings())
    events = list(_process_turn(app, b"RIFFDATA"))
    assert events[-1]["event"] == "error"


def test_app_terminal_process_turn_locked_requires_auth(monkeypatch):
    """ロック中はエージェントを動かさず本人確認を促す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._auth_coord, "ensure_authenticated", lambda *a, **k: False)
    monkeypatch.setattr(app._auth_coord, "is_locked", lambda: True)
    called = {"agent": False}
    monkeypatch.setattr(
        app._speech,
        "synthesize_response_stream",
        lambda deltas, slot_key="": called.__setitem__("agent", True) or iter([]),
    )
    events = list(_process_turn(app, b"RIFFDATA"))
    assert events[0]["event"] == "transcript"
    assert events[-1]["event"] == "error"
    assert "本人確認" in events[-1]["message"]
    assert called["agent"] is False
    # 本人確認用の発話はユーザ発話として記録しない。
    roles = [m["role"] for m in app._dashboard_state.snapshot()["messages"]]
    assert "user" not in roles


def test_app_terminal_process_turn_unlock_by_keyword(monkeypatch):
    """キーワードで解除できたら本人確認完了を返しエージェントは呼ばない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr(app._auth_coord, "ensure_authenticated", lambda *a, **k: False)
    monkeypatch.setattr(app._auth_coord, "is_locked", lambda: False)
    events = list(_process_turn(app, b"RIFFDATA"))
    kinds = [e["event"] for e in events]
    assert kinds == ["transcript", "text", "done"]
    assert events[1]["delta"] == "本人確認しました。"


def test_app_terminal_process_turn_agent_error(monkeypatch):
    """エージェント処理が例外を投げたらerrorイベントで終える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def _boom(deltas, slot_key=""):
        raise RuntimeError("agent down")
        yield  # pragma: no cover

    monkeypatch.setattr(app._speech, "synthesize_response_stream", _boom)
    events = list(_process_turn(app, b"RIFFDATA"))
    assert events[0]["event"] == "transcript"
    assert events[-1]["event"] == "error"


def test_app_terminal_process_turn_agent_stream_error(monkeypatch):
    """別スレッドで最初の差分を待つ間のエージェント例外もerrorイベントへ変換する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def broken_stream(_prompt):
        """最初の差分を返す前に失敗するエージェントを再現する。"""
        raise RuntimeError("agent down")

    monkeypatch.setattr(app._agent, "ask_stream", broken_stream)

    events = list(_process_turn(app, b"RIFFDATA"))

    assert events[0]["event"] == "transcript"
    assert events[1]["event"] == "progress"
    assert events[-1] == {"event": "error", "message": "エージェント応答の取得に失敗しました"}


def test_app_terminal_process_turn_agent_stream_error_after_delta(monkeypatch):
    """最初の差分後に別スレッドで起きた例外もerrorイベントへ変換する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def partially_broken_stream(_prompt):
        """一つ差分を返した後に失敗するエージェントを再現する。"""
        yield "途中"
        raise RuntimeError("agent down")

    monkeypatch.setattr(app._agent, "ask_stream", partially_broken_stream)

    events = list(_process_turn(app, b"RIFFDATA"))

    assert any(event.get("delta") == "途中" for event in events)
    assert events[-1] == {"event": "error", "message": "エージェント応答の取得に失敗しました"}


def test_app_terminal_list_and_next_slots(monkeypatch):
    """スロット一覧と巡回切替が現在スロットを反映する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    listing = app._terminal_slots.list_slots()
    assert listing["current"]["name"] == "作業"
    assert "model" in listing["current"]
    assert listing["slots"][0]["active"] is True
    switched = app._terminal_slots.next_slot()
    assert switched["current"]["name"] == "次"
    selected = app._terminal_slots.select_slot("作業", "codex")
    assert selected["current"]["name"] == "作業"


def test_app_terminal_previous_slot_uses_ptt_cycle_order_without_announcing(monkeypatch):
    """端末の前スロット操作は巡回対象の前を選び、母艦では読み上げない。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "agent_slots": (
                AgentSlot("作業", "codex", "/tmp"),
                AgentSlot("除外", "claude", "/tmp", ptt_cycle=False),
                AgentSlot("前", "antigravity", "/tmp"),
            ),
        }
    )
    app = ArgosApp(settings)
    announced = []
    monkeypatch.setattr(app._slot_announcer, "request", announced.append)

    switched = app._terminal_gateway.previous_slot()

    assert switched["current"]["name"] == "前"
    assert announced == []


def test_app_terminal_slot_switch_speaks_unread_response_on_terminal(monkeypatch):
    """端末の切替は、案内と未読応答を端末向けの音声で返し、母艦では読まない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._pending_slot_speech.put("antigravity\0次", "一文目。二文目です。")
    app._dashboard_state.set_slot_unread("次", "antigravity", True)

    events = list(app._terminal_gateway.switch_slot_events(True, True))

    assert [event["event"] for event in events] == ["slot", "audio", "text", "audio", "audio", "done"]
    assert events[0]["text"] == "次に切り替えました"
    assert events[0]["current"]["name"] == "次"
    assert base64.b64decode(str(events[1]["data"])) == "正規化:次に切り替えました".encode()
    assert base64.b64decode(str(events[3]["data"])) == "正規化:一文目。".encode()
    assert events[-1] == {"event": "done", "text": "一文目。二文目です。"}
    assert app._pending_responses.thread is None
    assert app._pending_slot_speech.is_empty()
    assert app._audio.played == []
    assert not app._dashboard_state.has_unread_slot("次")


def test_app_terminal_slot_switch_without_audio_returns_text_only(monkeypatch):
    """音声を求めない切替は、案内と未読応答の文だけを返す。未読がなければ本文は空。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._pending_slot_speech.put("antigravity\0次", "未読です。")

    events = list(app._terminal_slots.switch_slot_events(True, False))

    assert [event["event"] for event in events] == ["slot", "text", "done"]
    assert events[1] == {"event": "text", "delta": "未読です。"}
    previous = list(app._terminal_slots.switch_slot_events(False, True))
    assert [event["event"] for event in previous] == ["slot", "audio", "done"]
    assert previous[-1] == {"event": "done", "text": ""}


def test_terminal_slot_select_streams_unread_response_to_the_selecting_screen():
    """未読を受け取ると言って選んだ画面には、切替結果と未読応答をSSEで返す。言わなければJSONを返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        body = json.dumps({"name": "作業", "provider": "codex", "receive_unread": True}).encode()
        with _request(base_url + "/api/terminal/slots/select", method="POST", body=body, accept="text/event-stream, audio/wav") as response:
            events = _read_sse_events(response)
        assert [name for name, _ in events] == ["slot", "done"]
        assert handler.select_request == ("作業", "codex", True)
        plain = json.dumps({"name": "作業", "provider": "codex"}).encode()
        with _request(base_url + "/api/terminal/slots/select", method="POST", body=plain) as response:
            assert json.loads(response.read())["current"]["name"] == "作業"
        with pytest.raises(HTTPError) as missing:
            _request(base_url + "/api/terminal/slots/select", method="POST", body=json.dumps({"name": "作業"}).encode())
        assert missing.value.code == 400
    finally:
        server.stop()


def test_app_slot_select_plays_unread_response_only_on_the_selecting_screen(monkeypatch):
    """画面で選んだときは、未読応答を選んだ画面向けに返して未読を消し、母艦や通知の受け口では鳴らさない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._pending_slot_speech.put("antigravity\0次", "一文目。")
    app._dashboard_state.set_slot_unread("次", "antigravity", True)
    gateway = app._terminal_gateway
    gateway.use_terminal_speech()
    listener = gateway.subscribe_notices()

    events = list(gateway.select_slot_events("次", "antigravity", True))

    assert [event["event"] for event in events] == ["slot", "text", "audio", "done"]
    assert events[0]["current"]["name"] == "次"
    assert base64.b64decode(str(events[2]["data"])) == "正規化:一文目。".encode()
    assert app._audio.played == []
    assert listener.empty()
    assert not app._dashboard_state.has_unread_slot("次")


def test_app_slot_select_without_receiver_stays_silent(monkeypatch):
    """結果を音で受け取らない選択（ほかの ARGOS など）では、どこでも鳴らさず、未読の印は消す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._pending_slot_speech.put("antigravity\0次", "一文目。")
    app._dashboard_state.set_slot_unread("次", "antigravity", True)
    gateway = app._terminal_gateway
    gateway.use_terminal_speech()
    listener = gateway.subscribe_notices()

    assert gateway.select_slot("次", "antigravity")["current"]["name"] == "次"

    assert app._audio.played == []
    assert listener.empty()
    assert not app._dashboard_state.has_unread_slot("次")
    assert app._pending_slot_speech.is_empty()


def test_app_muted_slot_switch_returns_text_without_audio(monkeypatch):
    """ミュート中は、切替の案内も未読応答も音声にせず、本文だけを返す。未読は消す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._speech.set_muted(True)
    app._pending_slot_speech.put("antigravity\0次", "未読です。")
    app._dashboard_state.set_slot_unread("次", "antigravity", True)

    events = list(app._terminal_slots.switch_slot_events(True, True))

    assert [event["event"] for event in events] == ["slot", "text", "done"]
    assert not app._dashboard_state.has_unread_slot("次")
    previous = list(app._terminal_slots.switch_slot_events(False, True))
    assert [event["event"] for event in previous] == ["slot", "done"]


def test_app_muted_does_not_send_unread_response_to_notice_listener(monkeypatch):
    """ミュート中は、未読応答を通知の受け口へ送らない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    listener = app._terminal_gateway.subscribe_notices()
    app._speech.set_muted(True)

    app._pending_responses.publish_to_terminal("一文目。", "antigravity\0次")

    assert listener.empty()


def test_app_plays_notice_where_speech_was_last_used(monkeypatch):
    """通知は最後に音声で操作された側で鳴らし、端末がつながっていなければ、つなぎ直したときに送る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    played = []
    monkeypatch.setattr(app._speech, "play_notice_audio", lambda wav, text="": played.append(text) or True)
    gateway = app._terminal_gateway

    assert app._pending_responses.play_notice(b"WAV", "母艦で") is True
    gateway.use_terminal_speech()
    assert app._pending_responses.play_notice(b"WAV", "切れている間") is True
    listener = gateway.subscribe_notices()
    assert app._pending_responses.play_notice(b"WAV", "端末で") is True
    app._slot_cycler.next_slot()
    assert app._pending_responses.play_notice(b"WAV", "また母艦で") is True
    gateway.unsubscribe_notices(listener)

    assert played == ["母艦で", "また母艦で"]
    assert listener.get_nowait()["text"] == "切れている間"
    notice = listener.get_nowait()
    assert notice.pop("id") > 0
    assert notice == {"event": "notice", "text": "端末で", "format": "wav", "data": base64.b64encode(b"WAV").decode()}
    assert listener.empty()


def test_app_marks_mothership_on_ptt_wakeword_and_previous_slot(monkeypatch):
    """母艦のPTT・ウェイクワード・前スロットの操作で、鳴らす先を母艦へ戻す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    for operate in (app._ptt.press, app._wakeword.on_detected, app._slot_cycler.previous_slot):
        app._speech_route.use_terminal()
        operate()
        assert app._speech_route.is_terminal() is False


def test_app_sends_late_response_to_terminal(monkeypatch):
    """鳴らす先が端末なら、現在スロットへ後から届いた応答を端末へ送る。つながっていなければ未読に残す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    gateway = app._terminal_gateway
    gateway.use_terminal_speech()
    app._pending_slot_speech.put("codex\0作業", "一文目。二文目です。")

    app._pending_responses.start()
    assert app._pending_slot_speech.peek("codex\0作業") == "一文目。二文目です。"
    assert app._dashboard_state.has_unread_slot("作業")

    listener = gateway.subscribe_notices()
    app._pending_responses.start()
    assert app._pending_responses.thread is not None
    app._pending_responses.thread.join(timeout=1)
    notices = [listener.get_nowait() for _ in range(2)]
    assert [notice["text"] for notice in notices] == ["一文目。二文目です。", ""]
    assert base64.b64decode(str(notices[1]["data"])) == "正規化:二文目です。".encode()
    assert app._audio.played == []
    assert app._pending_slot_speech.is_empty()
    assert not app._dashboard_state.has_unread_slot("作業")


def test_app_terminal_previous_slot_without_slots_returns_listing(monkeypatch):
    """スロットがなければ切り替えずに一覧を返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "agent_slots": ()}))
    monkeypatch.setattr(app._terminal_slots, "list_slots", lambda: {"slots": []})

    assert app._terminal_slots.previous_slot() == {"slots": []}


def test_terminal_slot_switch_resets_old_slot_status(monkeypatch):
    """処理中に別スロットへ切り替えると選択先は待機表示になる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    token = app._status.current_generation()
    app._status.set(token, "thinking")

    app._terminal_slots.next_slot()

    assert app._dashboard_state.status_code() == "ready"


def test_terminal_turn_marks_completed_background_slot_unread(monkeypatch):
    """切替後に元スロットの文字回答が完了すると未読表示にする。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def switch_then_respond(prompt):
        """応答中に別スロットへ切り替えて回答を返す。"""
        app._terminal_slots.next_slot()
        yield "裏で完了"

    monkeypatch.setattr(app._agent, "ask_stream", switch_then_respond)
    events = list(_process_turn(app, text="質問", want_audio=False))

    assert events[-1] == {"event": "done", "text": "裏で完了"}
    slots = {(slot["provider"], slot["name"]): slot for slot in app._dashboard_state.snapshot()["slots"]}
    assert slots[("codex", "作業")]["unread"] is True
    assert app._dashboard_state.status_code() == "ready"


def test_terminal_gateway_delegates(monkeypatch):
    """端末の窓口が各操作を受け持ちの部品へ任せる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    gateway = app._terminal_gateway
    assert gateway.list_slots()["current"]["name"] == "作業"
    assert gateway.next_slot()["current"]["name"] == "次"
    assert gateway.select_slot("作業", "codex")["current"]["name"] == "作業"
    asset_id = app._progress_audio.add(b"WAV")
    assert gateway.progress_audio(asset_id) == b"WAV"


# --- SpeechController.synthesize_response_stream ---


def _speech_settings():
    """dry_run無効・VOICEVOX設定済みの合成テスト用Settings。"""
    return Settings(**{**_settings().__dict__, "dry_run": False, "tts_cache_enabled": False})


def test_synthesize_response_stream_yields_text_and_audio():
    """応答差分をテキストと文単位の合成WAVへ変換する。"""
    from argos.core.speech_controller import SpeechController, SpeechOutputs
    from argos.core.speech_synthesis import SlotVoices, SpeechSynthesizer, TtsEngines

    class _Filter:
        def normalize(self, text):
            return f"norm:{text}"

    class _Voicevox:
        def synthesize(self, text, speaker=None):
            return text.encode("utf-8")

    settings = _speech_settings()
    synthesizer = SpeechSynthesizer(
        settings,
        TtsEngines(_Filter(), _Voicevox(), None, None),
        SlotVoices({}, settings.voicevox.speaker, lambda: ""),
        lambda source, exc: None,
    )
    speech = SpeechController(
        settings,
        synthesizer,
        SpeechOutputs(None, None, DashboardState(), None, lambda source, exc: None),
        lambda key: True,
        threading.Event(),
    )
    events = list(speech.synthesize_response_stream(iter(["こんにちは。", "元気？"])))
    kinds = [k for k, _ in events]
    assert kinds.count("text") == 2
    # 「こんにちは。」で区切られ1文分の音声が出る。末尾「元気？」はflushで音声化。
    audio = [payload for kind, payload in events if kind == "audio"]
    assert audio and audio[0] == "norm:こんにちは。".encode("utf-8")


# --- Opus対応 ---
def _make_test_wav(seconds: float = 0.2) -> bytes:
    """テスト用の小さな正弦波WAVを生成する。"""
    import io
    import math
    import struct
    import wave

    frames = int(16000 * seconds)
    buf = io.BytesIO()
    with wave.open(buf, "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"".join(struct.pack("<h", int(10000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(frames)))
    return buf.getvalue()


def test_terminal_turn_accepts_opus_upload():
    """Content-TypeがOgg Opusの音声はWAVへデコードしてから処理する。"""
    from argos.services.audio.opus_codec import encode_wav_to_opus

    wav = _make_test_wav()
    opus = encode_wav_to_opus(wav)
    assert len(opus) < len(wav)
    handler = FakeTerminalHandler([{"event": "done", "text": "OK"}])
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/turn", method="POST", body=opus, content_type="audio/ogg") as response:
            events = _read_sse_events(response)
        assert [name for name, _ in events] == ["done"]
        assert handler.received_wav.startswith(b"RIFF")
    finally:
        server.stop()


def test_terminal_turn_accepts_browser_mp4_audio(monkeypatch):
    """Safariのaudio/mp4録音はWAVへ変換してから処理する。"""
    monkeypatch.setattr("argos.services.dashboard.terminal_turn_routes.decode_audio_to_wav", lambda data: b"RIFF" + data)
    handler = FakeTerminalHandler([{"event": "done", "text": "OK"}])
    server, base_url = _start_server(handler)
    try:
        with _request(
            base_url + "/api/terminal/turn",
            method="POST",
            body=b"MP4DATA",
            content_type="audio/mp4",
        ) as response:
            assert _read_sse_events(response)[-1][0] == "done"
        assert handler.received_wav == b"RIFFMP4DATA"
    finally:
        server.stop()


def test_terminal_turn_rejects_broken_opus():
    """Opusとして解釈できないボディは400を返す。"""
    handler = FakeTerminalHandler([])
    server, base_url = _start_server(handler)
    try:
        with pytest.raises(HTTPError) as exc_info:
            _request(base_url + "/api/terminal/turn", method="POST", body=b"not-opus", content_type="audio/ogg")
        assert exc_info.value.code == 400
    finally:
        server.stop()


def test_terminal_turn_returns_opus_audio_when_requested():
    """X-Argos-Audio: opus のとき応答音声チャンクをOpusで返す。"""
    from argos.services.audio.opus_codec import decode_opus_to_wav

    wav = _make_test_wav()
    turn_events = [
        {"event": "audio", "seq": 0, "format": "wav", "data": base64.b64encode(wav).decode("ascii")},
        {"event": "done", "text": "OK"},
    ]
    handler = FakeTerminalHandler(turn_events)
    server, base_url = _start_server(handler)
    try:
        request = Request(
            base_url + "/api/terminal/turn",
            data=b"RIFFDATA",
            headers={
                "Authorization": "Bearer secret",
                "Content-Type": "audio/wav",
                "X-Argos-Audio": "opus",
            },
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            events = _read_sse_events(response)
        audio_events = [payload for name, payload in events if name == "audio"]
        assert audio_events[0]["format"] == "opus"
        decoded = decode_opus_to_wav(base64.b64decode(audio_events[0]["data"]))
        assert decoded.startswith(b"RIFF")
    finally:
        server.stop()


def test_terminal_turn_keeps_wav_audio_by_default():
    """Opus要求ヘッダが無ければ応答音声はWAVのまま返す。"""
    turn_events = [
        {"event": "audio", "seq": 0, "format": "wav", "data": base64.b64encode(b"WAVDATA").decode("ascii")},
        {"event": "done", "text": "OK"},
    ]
    handler = FakeTerminalHandler(turn_events)
    server, base_url = _start_server(handler)
    try:
        with _request(base_url + "/api/terminal/turn", method="POST", body=b"RIFFDATA", content_type="audio/wav") as response:
            events = _read_sse_events(response)
        audio_events = [payload for name, payload in events if name == "audio"]
        assert audio_events[0]["format"] == "wav"
        assert base64.b64decode(audio_events[0]["data"]) == b"WAVDATA"
    finally:
        server.stop()
