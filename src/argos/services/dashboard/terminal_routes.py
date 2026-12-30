"""端末 API のうち、スロット・履歴・通知・進み具合の音声・端末表示・ストリーミングの受け口。"""

from __future__ import annotations

import logging
import queue
import re
from dataclasses import asdict
from http import HTTPStatus
from urllib.parse import urlparse

from requests import RequestException

from argos.services.agent.console.protocol import parse_console_command
from argos.services.dashboard.request_base import MAX_BODY_BYTES
from argos.services.dashboard.terminal_events import (
    accepts_event_stream,
    encode_audio_event_to_opus,
)
from argos.services.dashboard.terminal_gateway import (
    CalledTurnFactory,
    TerminalGateway,
)
from argos.services.dashboard.terminal_stream_endpoint import (
    StreamTurnFactory,
    serve_terminal_stream,
)
from argos.services.dashboard.terminal_turn_routes import TerminalTurnRoutes
from argos.services.dashboard.websocket_channel import ServerWebSocket

log = logging.getLogger(__name__)

TERMINAL_PROGRESS_AUDIO_PREFIX = "/api/terminal/progress-audio/"
# 進み具合の音声は内容の SHA-256（16進64文字）で名前を付けるので、ずっとキャッシュしてよい
PROGRESS_AUDIO_NAME = re.compile(r"[0-9a-f]{64}\.wav")
TERMINAL_PROGRESS_CACHE_CONTROL = "private, max-age=31536000, immutable"
# つなぎ直した端末が Last-Event-ID で伝える、最後に受け取った知らせの番号
NOTICE_ID = re.compile(r"[0-9]{1,19}")
# 通知ストリームの生存確認の間隔。端末はこの数倍届かなければ、切れたとみなしてつなぎ直す。
NOTICE_KEEPALIVE_SECONDS = 15
# 端末表示の操作で起きた失敗と、返す HTTP の状態・理由（None なら例外の文言をそのまま返す）。
# ここにない OSError と RequestException は、端末との接続が切れたものとして扱う。
CONSOLE_ERRORS: tuple[tuple[type[Exception], HTTPStatus, str | None], ...] = (
    (KeyError, HTTPStatus.NOT_FOUND, "端末接続がありません"),
    (ValueError, HTTPStatus.BAD_REQUEST, None),
    (RuntimeError, HTTPStatus.CONFLICT, None),
)
CONSOLE_DISCONNECTED = (HTTPStatus.BAD_GATEWAY, "端末への接続が切れました")


class TerminalRoutes(TerminalTurnRoutes):
    """端末（スマホのアプリ・グリッドの画面・PiZero）向けの API。"""

    def _send_slots(self) -> None:
        """スロットの一覧を返す。"""
        terminal = self._token_and_terminal()
        if terminal is not None:
            self._send_json(terminal.list_slots())

    def _send_history(self) -> None:
        """スロットの会話の履歴を返す。"""
        terminal = self._token_and_terminal()
        if terminal is None:
            return
        name, provider = self._query("name").strip(), self._query("provider").strip()
        try:
            if not name or not provider:
                raise ValueError("スロット名とproviderが必要です")
            response = terminal.slot_history(name, provider)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self._send_json(response)

    def _switch_slot(self) -> None:
        """次か前のスロットへ切り替える。SSE を求めた端末には、案内と未読応答をイベントで返す。"""
        terminal = self._token_and_terminal()
        if terminal is None:
            return
        is_next = self._request_path().endswith("/next")
        self._note_notice_listener(terminal)
        if not accepts_event_stream(self.headers.get("Accept", "")):
            switch = terminal.next_slot if is_next else terminal.previous_slot
            self._send_json(switch(keeps_unread=self._keeps_unread()))
            return
        want_audio = self._wants_turn_audio()
        self._start_event_stream(is_finite=True)
        self._write_terminal_events(lambda: terminal.switch_slot_events(is_next, want_audio), want_audio, "端末のスロット切替")

    def _keeps_unread(self) -> bool:
        """切り替えだけを頼み、未読応答は呼び出し元があとで読ませる（unread=keep）かを返す。"""
        return self._query("unread") == "keep"

    def _select_slot(self) -> None:
        """スロットを選ぶ。未読を受け取ると言った画面にはSSEで、ほかにはJSONで返す。"""
        terminal = self._token_and_terminal()
        if terminal is None:
            return
        try:
            payload = self._read_json(MAX_BODY_BYTES)
            name = str(payload.get("name", "")).strip()
            provider = str(payload.get("provider", "")).strip()
            if not name or not provider:
                raise ValueError("スロット名とproviderが必要です")
            if payload.get("receive_unread") is not True:
                self._send_json(terminal.select_slot(name, provider, keeps_unread=self._keeps_unread()))
                return
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        want_audio = self._wants_turn_audio()
        self._start_event_stream(is_finite=True)
        self._write_terminal_events(lambda: terminal.select_slot_events(name, provider, want_audio), want_audio, "画面のスロット選択")

    def _send_progress_audio(self) -> None:
        """内容ハッシュで登録された短い進捗音声を長期キャッシュ可能に配信する。"""
        terminal = self._token_and_terminal()
        if terminal is None:
            return
        filename = self._request_path().removeprefix(TERMINAL_PROGRESS_AUDIO_PREFIX)
        wav_data = terminal.progress_audio(filename.removesuffix(".wav")) if PROGRESS_AUDIO_NAME.fullmatch(filename) else None
        if wav_data is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        etag = f'"{filename.removesuffix(".wav")}"'
        cache_headers = [("Cache-Control", TERMINAL_PROGRESS_CACHE_CONTROL), ("ETag", etag), ("Vary", "Authorization, Cookie")]
        if self.headers.get("If-None-Match") == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            for name, value in cache_headers:
                self.send_header(name, value)
            self.end_headers()
            return
        self._send_body(wav_data, "audio/wav", headers=cache_headers)

    def _send_notices(self) -> None:
        """ARGOSから鳴らす音を、つながっている間ずっと端末へSSEで送る。"""
        terminal = self._token_and_terminal()
        if terminal is None:
            return
        last_event_id = self._header("Last-Event-ID")
        listener = terminal.subscribe_notices(int(last_event_id) if NOTICE_ID.fullmatch(last_event_id) else None)
        wants_opus = self._header("X-Argos-Audio").lower() == "opus"
        self._start_event_stream()
        try:
            self._write_event("ready", {})
            while True:
                try:
                    event = listener.get(timeout=NOTICE_KEEPALIVE_SECONDS)
                except queue.Empty:
                    self._write_keepalive()
                else:
                    self._write_event("notice", encode_audio_event_to_opus(event) if wants_opus else event)
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            terminal.unsubscribe_notices(listener)

    def _serve_stream(self) -> None:
        """端末からのストリーミングを、この接続を WebSocket に切り替えて受ける。"""
        if not self._require_token():
            return
        terminal = self._terminal("端末のストリーミングは無効です")
        if terminal is None:
            return
        factory: StreamTurnFactory = terminal
        if self._is_wakeword_call():
            factory = CalledTurnFactory(terminal, lambda: self._note_notice_listener(terminal))
        else:
            self._note_notice_listener(terminal)
        # 切り替えた後は HTTP として使わない。
        self.close_connection = True
        channel = ServerWebSocket.accept(self.rfile, self.connection, self.path, self.headers.items())
        log.info("dashboard websocket: %s %s", self.path, "accepted" if channel else "rejected")
        if channel is not None:
            serve_terminal_stream(channel, factory, encode_audio_event_to_opus, self._drops_muted_voice)

    def _read_console(self) -> None:
        """端末表示の新しい出力を返す（長いポーリング）。"""
        try:
            offset = int(self._query("offset", "0"))
        except ValueError:
            offset = -1
        self._handle_console({"action": "read", "connection_id": self._query("connection_id"), "offset": offset})

    def _operate_console(self) -> None:
        """端末表示を開く・書く・大きさを変える・閉じる。"""
        if not self._require_token():
            return
        try:
            payload = self._read_json(MAX_BODY_BYTES)
        except ValueError as error:
            self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            return
        self._handle_console(payload)

    def _handle_console(self, payload: object) -> None:
        """閲覧権限だけでシェル操作を許可せず、同一オリジンを確認する。"""
        if not self._require_token():
            return
        origin = self.headers.get("Origin", "")
        if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
            self._send_console_reply({"error": "端末操作の接続元が不正です"}, HTTPStatus.FORBIDDEN)
            return
        terminal = self.context.handlers.terminal
        if terminal is None:
            self._send_console_reply({"error": "端末表示は無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        try:
            response = terminal.console_request(parse_console_command(payload))
        except (KeyError, ValueError, RuntimeError, OSError, RequestException) as error:
            status, message = _console_error_reply(error)
            self._send_console_reply({"error": message}, status)
            return
        self._send_console_reply(asdict(response))

    def _send_console_reply(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
        """タブ移動で長時間ポーリングが中断されても異常ログにしない。"""
        try:
            self._send_json(payload, status)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _token_and_terminal(self) -> TerminalGateway | None:
        """Bearer 認証を確かめ、端末 API の口を返す。どちらかがだめなら応答を返して None。"""
        if not self._require_token():
            return None
        return self._terminal()


def _console_error_reply(error: Exception) -> tuple[HTTPStatus, str]:
    """端末表示の操作の失敗を、返す HTTP の状態と理由にする。"""
    for error_type, status, message in CONSOLE_ERRORS:
        if isinstance(error, error_type):
            return status, message if message is not None else str(error)
    return CONSOLE_DISCONNECTED
