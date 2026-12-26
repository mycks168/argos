"""ダッシュボードの受け口（argos.services.dashboard の *_routes など）の、分岐ごとの動きのテスト。"""

import http.client
import json
import queue
from email.message import Message
from pathlib import Path

import pytest
from test_terminal_api import FakeTerminalHandler

from argos.services.audio.opus_codec import OpusCodecError
from argos.services.dashboard import (
    page_routes,
    settings_routes,
    terminal_events,
    upload_routes,
)
from argos.services.dashboard.event_payloads import apply_event
from argos.services.dashboard.page_layout import choose_layout
from argos.services.dashboard.request_base import DashboardContext
from argos.services.dashboard.request_handler import DashboardRequestHandler
from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
    UploadStore,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.terminal_routes import _console_error_reply

TOKEN = "secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Server:
    """テストごとに起動するダッシュボードのサーバーと、生の HTTP 要求。"""

    def __init__(self, config=None, handlers=None):
        """設定と口を受け取り、起動する。"""
        self.server = DashboardServer(DashboardState(), config or DashboardServerConfig("127.0.0.1", 0, TOKEN), handlers)
        self.server.start()

    def request(self, method, path, body=b"", headers=None):
        """要求を送り、状態と本文を返す。Content-Length も自分で決められるよう http.client を使う。"""
        host, port = self.server.address
        connection = http.client.HTTPConnection(host, port, timeout=3)
        sent = {"Content-Length": str(len(body)), **(headers or {})}
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        content = response.read()
        connection.close()
        return response.status, content

    def json(self, method, path, payload, headers=None):
        """JSON を送り、状態と JSON の本文を返す。"""
        status, content = self.request(method, path, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json", **(headers or {})})
        return status, json.loads(content) if content else None

    def stop(self):
        """止める。"""
        self.server.stop()


@pytest.fixture
def server():
    """端末の口を持たないサーバー。"""
    running = Server()
    yield running
    running.stop()


@pytest.fixture
def terminal_server():
    """偽の端末の口を持つサーバー。"""
    running = Server(handlers=DashboardHandlers(terminal=FakeTerminalHandler([])))
    yield running
    running.stop()


# --- 純粋な関数 ---


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"type": "overlay", "overlay_type": "map", "title": "t", "target_slot": "left"}, "target_slot"),
        ({"type": "clear_overlay", "target_slot": "left"}, "target_slot"),
        ({"type": "status", "label": "x"}, "code は必須"),
        ({"type": "status", "code": 1, "label": "x"}, "文字列"),
        ({"type": "status", "code": "x" * 41, "label": "x"}, "長すぎ"),
    ],
)
def test_apply_event_rejects_invalid_payload(payload, message):
    """形の違うイベントは、どの項目が違うかを添えて止める。"""
    with pytest.raises(ValueError, match=message):
        apply_event(DashboardState(), payload)


def test_apply_event_drops_non_object_options(monkeypatch):
    """重ね表示の options がオブジェクトでなければ、付けずに出す。"""
    state = DashboardState()
    pushed = []
    monkeypatch.setattr(state, "push_overlay", lambda target, overlay, replace_top=False: pushed.append(overlay))
    apply_event(state, {"type": "overlay", "overlay_type": "map", "title": "地図", "options": [1, 2]})
    assert pushed[0].options is None


def test_choose_layout_opens_settings_on_standard():
    """グリッドを選んでいても、設定画面を開くときは標準にする。"""
    layout = choose_layout(cookie_layout="grid", default_layout="standard", startup_layout="", requested_layout="", is_opening_settings=True)
    assert layout == "standard"


def test_encode_audio_event_keeps_wav_when_encoding_fails(monkeypatch):
    """Opus にできなければ、WAV のまま返す。"""

    def fail(wav):
        """変換の失敗を起こす。"""
        raise OpusCodecError("ffmpeg がない")

    monkeypatch.setattr(terminal_events, "encode_wav_to_opus", fail)
    event = {"event": "audio", "format": "wav", "data": "UklGRg=="}
    assert terminal_events.encode_audio_event_to_opus(event) is event


def test_console_error_reply_treats_other_errors_as_disconnect():
    """表にない失敗（接続の失敗など）は、端末との接続が切れたものとして返す。"""
    assert _console_error_reply(ConnectionRefusedError())[0] == 502
    assert _console_error_reply(ValueError("壊れた要求")) == (400, "壊れた要求")


def test_prune_uploads_edge_cases(tmp_path, monkeypatch):
    """残す枚数が0以下・フォルダがない・消せないファイルがあっても止まらない。"""
    upload_routes.prune_uploads(tmp_path, 0)
    upload_routes.prune_uploads(tmp_path / "none", 1)
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"x")

    def deny(self, missing_ok=False):
        """消せないことにする。"""
        raise PermissionError(str(self))

    monkeypatch.setattr(Path, "unlink", deny)
    upload_routes.prune_uploads(tmp_path, 1)
    assert len(list(tmp_path.iterdir())) == 2


# --- サーバーの起動と停止 ---


def test_server_address_before_start_and_stop_without_start():
    """起動前は設定の宛先を返し、起動前に止めても何も起きない。"""
    stopped = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 8123, TOKEN))
    assert stopped.address == ("127.0.0.1", 8123)
    stopped.stop()


# --- 認証と振り分け ---


def test_unknown_path_is_not_found(server):
    """表にないパスは 404。"""
    assert server.request("POST", "/api/unknown")[0] == 404


def test_update_api_without_token_is_unavailable():
    """トークンが未設定なら、更新系の API は 503。"""
    running = Server(DashboardServerConfig("127.0.0.1", 0, ""))
    try:
        assert running.request("GET", "/api/config")[0] == 503
    finally:
        running.stop()


def test_missing_static_file_and_camera_image_are_not_found(tmp_path):
    """ない静的ファイルと、まだ撮っていないカメラの画像は 404。"""
    running = Server(DashboardServerConfig("127.0.0.1", 0, TOKEN, camera_snapshot_path=tmp_path / "none.jpg"))
    try:
        assert running.request("GET", "/static/none.js")[0] == 404
        assert running.request("GET", "/camera/latest.jpg")[0] == 404
    finally:
        running.stop()


# --- 設定と操作 ---


def test_settings_routes_require_token(server):
    """設定・音声機器・操作の API は、トークンがなければ 401。"""
    for method, path in (
        ("GET", "/api/config/audio-devices"),
        ("POST", "/api/config/test-microphone"),
        ("PUT", "/api/config"),
        ("POST", "/api/control"),
    ):
        assert server.request(method, path)[0] == 401


def test_settings_form_read_error_is_server_error(server, monkeypatch):
    """設定ファイルが読めなければ 500 と理由を返す。"""

    def broken(path):
        """読めない設定を起こす。"""
        raise ValueError("YAMLが壊れています")

    monkeypatch.setattr(settings_routes, "load_settings_form", broken)
    status, payload = server.json("GET", "/api/config", None, AUTH)
    assert (status, payload) == (500, {"error": "YAMLが壊れています"})


def test_audio_device_test_errors(server, monkeypatch):
    """要求が壊れていれば 400、機器を確かめられなければ 500。"""
    status, _ = server.request("POST", "/api/config/test-speaker", b"{", {**AUTH, "Content-Type": "application/json"})
    assert status == 400

    def unavailable(device):
        """機器が使えないことにする。"""
        raise OSError(device)

    monkeypatch.setattr(settings_routes, "measure_microphone", unavailable)
    status, payload = server.json("POST", "/api/config/test-microphone", {"device": "mic"}, AUTH)
    assert (status, payload) == (500, {"error": "音声デバイスを確認できませんでした"})
    monkeypatch.setattr(settings_routes, "play_speaker_test", lambda device: {"played": device})
    assert server.json("POST", "/api/config/test-speaker", {"device": "spk"}, AUTH) == (200, {"played": "spk"})


def test_settings_save_errors(server, monkeypatch):
    """保存の要求が壊れていれば 400、書けなければ 500。"""
    assert server.request("PUT", "/api/config", b"{", {**AUTH, "Content-Type": "application/json"})[0] == 400
    monkeypatch.setattr(settings_routes, "changed_setting_keys", lambda path, values: [])

    def read_only(path, values):
        """書けない設定ファイルを起こす。"""
        raise PermissionError(str(path))

    monkeypatch.setattr(settings_routes, "save_settings_form", read_only)
    status, payload = server.json("PUT", "/api/config", {"values": {}}, AUTH)
    assert (status, payload) == (500, {"error": "設定ファイルを保存できませんでした"})


def test_events_and_control_reject_bad_requests(server):
    """形の違うイベント・壊れた操作・口のない操作は 400。"""
    assert server.json("POST", "/api/events", {"type": "unknown"}, AUTH)[0] == 400
    assert server.request("POST", "/api/control", b"{", {**AUTH, "Content-Type": "application/json"})[0] == 400
    status, payload = server.json("POST", "/api/control", {"action": "mute"}, AUTH)
    assert (status, payload) == (400, {"error": "コントロールAPIは無効です"})


# --- アップロード ---


def test_upload_rejects_bad_length_and_serves_missing_as_not_found(tmp_path):
    """Content-Length が数でない・0 のときは 400、ない画像は 404。"""
    running = Server(DashboardServerConfig("127.0.0.1", 0, TOKEN, uploads=UploadStore(directory=tmp_path)))
    try:
        headers = {**AUTH, "Content-Type": "image/png"}
        assert running.request("POST", "/api/uploads", b"", {**headers, "Content-Length": "x"})[0] == 400
        assert running.request("POST", "/api/uploads", b"", headers)[0] == 400
        assert running.request("GET", "/uploads/none.png")[0] == 404
    finally:
        running.stop()


# --- 端末 API ---


def test_terminal_routes_require_token_and_gateway(server, terminal_server):
    """端末 API は、トークンがなければ 401、口がなければ 503。"""
    for method, path in (("GET", "/api/terminal/history"), ("POST", "/api/terminal/slots/next"), ("POST", "/api/terminal/slots/select"), ("POST", "/api/terminal/turn")):
        assert terminal_server.request(method, path)[0] == 401
        assert server.request(method, path, b"", AUTH)[0] == 503


def test_terminal_history_requires_slot(terminal_server):
    """履歴はスロット名と provider が要る。"""
    status, payload = terminal_server.json("GET", "/api/terminal/history?name=work", None, AUTH)
    assert (status, payload) == (400, {"error": "スロット名とproviderが必要です"})


def test_console_routes(server, terminal_server):
    """端末表示: 壊れた offset は -1 として読み、壊れた要求は 400、トークンがなければ 401、口がなければ 503。"""
    assert terminal_server.request("GET", "/api/terminal/console?offset=x&connection_id=c", headers=AUTH)[0] == 400
    assert terminal_server.request("POST", "/api/terminal/console", b"{", {**AUTH, "Content-Type": "application/json"})[0] == 400
    assert terminal_server.request("POST", "/api/terminal/console")[0] == 401
    assert terminal_server.request("GET", "/api/terminal/console")[0] == 401
    assert server.json("POST", "/api/terminal/console", {"action": "read"}, AUTH) == (503, {"error": "端末表示は無効です"})


def test_terminal_turn_rejects_bad_input(terminal_server):
    """スロットの片方だけ・Content-Length が数でない・UTF-8 でない文字は 400。"""
    headers = {**AUTH, "Content-Type": "text/plain"}
    assert terminal_server.request("POST", "/api/terminal/turn?name=work", b"x", headers)[0] == 400
    assert terminal_server.request("POST", "/api/terminal/turn", b"x", {**headers, "Content-Length": "x"})[0] == 400
    status, content = terminal_server.request("POST", "/api/terminal/turn", b"\xff", headers)
    assert (status, json.loads(content)) == (400, {"error": "テキストのデコードに失敗しました"})


# --- 接続が切れたとき（受け口の関数を直接呼ぶ） ---


class BrokenWriter:
    """何回か書いたあと、接続が切れたことにする書き込み先。"""

    def __init__(self, writes_before_break=0):
        """切れるまでに書ける回数を決める。"""
        self.writes_left = writes_before_break
        self.written = []

    def write(self, data):
        """書いた内容を残し、回数を使い切ったら切れる。"""
        if self.writes_left <= 0:
            raise BrokenPipeError
        self.writes_left -= 1
        self.written.append(data)

    def flush(self):
        """何もしない。"""


def _handler(state=None, writer=None, terminal=None, path="/"):
    """ソケットなしで受け口を作る。"""
    handler = object.__new__(DashboardRequestHandler)
    handler.context = DashboardContext(state or DashboardState(), DashboardServerConfig("127.0.0.1", 0, TOKEN), DashboardHandlers(terminal=terminal))
    handler.headers = Message()
    handler.path = path
    handler.wfile = writer or BrokenWriter()
    handler.request_version = "HTTP/1.1"
    handler.requestline = "GET / HTTP/1.1"
    handler.command = "GET"
    handler.close_connection = False
    handler.log_message = lambda *args: None
    return handler


def test_state_stream_sends_updates_and_keepalive_until_disconnect(monkeypatch):
    """状態の更新と生存確認を送り、切れたら受け口を外す。"""
    state = DashboardState()
    subscriber = queue.Queue()
    subscriber.put(7)
    released = []
    monkeypatch.setattr(state, "subscribe", lambda: subscriber)
    monkeypatch.setattr(state, "unsubscribe", released.append)
    monkeypatch.setattr(page_routes, "STATE_KEEPALIVE_SECONDS", 0.01)
    writer = BrokenWriter(writes_before_break=4)
    _handler(state, writer)._send_state_stream()
    body = b"".join(writer.written)
    assert b"event: ready" in body
    assert b'event: update\ndata: {"revision": 7}' in body
    assert b": keepalive" in body
    assert released == [subscriber]


def test_console_reply_ignores_disconnect():
    """長いポーリングの途中で切れても、例外にしない。"""
    _handler()._send_console_reply({"output": ""})


def test_terminal_events_stop_quietly_when_disconnected():
    """イベントを書く途中で切れたら、そこでやめる。"""
    handler = _handler(writer=BrokenWriter())
    handler._write_terminal_events(lambda: iter([{"event": "text"}]), False, "テスト")


def test_terminal_events_error_event_ignores_disconnect():
    """失敗を知らせる error イベントを書く途中で切れても、例外にしない。"""

    def failing():
        """イベントを作る途中で失敗する。"""
        raise RuntimeError("合成できない")

    _handler(writer=BrokenWriter())._write_terminal_events(failing, False, "テスト")
