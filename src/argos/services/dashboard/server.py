"""HDMI ダッシュボード用HTTP APIとSSE配信。"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import queue
import ssl
import subprocess
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

from requests import RequestException

from argos.services.agent.console.protocol import parse_console_command
from argos.services.audio.opus_codec import (
    OpusCodecError,
    decode_audio_to_wav,
    encode_wav_to_opus,
)
from argos.services.dashboard.audio_devices import (
    list_audio_devices,
    measure_microphone,
    play_speaker_test,
)
from argos.services.dashboard.dashboard_models import (
    NotificationLook,
    NotificationSpeech,
    OverlayContent,
)
from argos.services.dashboard.location import DEFAULT_GPS_DEVICE_PATH, read_location
from argos.services.dashboard.settings_config import (
    changed_setting_keys,
    load_settings_form,
    needs_runner_restart,
    save_settings_form,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.status_labels import STATUS_LABELS
from argos.services.dashboard.terminal_stream_endpoint import (
    is_valid_turn_id,
    serve_terminal_stream,
)
from argos.services.dashboard.tls import ensure_self_signed_certificate
from argos.services.dashboard.websocket_channel import ServerWebSocket
from argos.services.http_base import JsonRequestHandler, bearer_header_matches

log = logging.getLogger(__name__)


class TerminalTurnHandler(Protocol):
    """既存ターンと送信済み端末回答をHTTP層から呼び出す契約。"""

    def process_turn(self, wav_bytes: bytes | None = None, *, text: str | None = None, want_audio: bool = True,
                     slot_name: str = "", slot_provider: str = "") -> Iterator[dict[str, object]]:
        """入力を送信して会話イベントを生成する。"""

    def observe_turn(self, text: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[dict[str, object]]:
        """送信済み入力の回答を取得する。"""

    def background_turn(self, event_id: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[dict[str, object]]:
        """通常入力と独立して子の完了回答を取得する。"""


class SlotSelectHandler(Protocol):
    """画面からのスロット選択をHTTP層から呼び出す契約。"""

    def select_slot(self, name: str, provider: str) -> dict[str, object]:
        """指定スロットへ切り替え、切替後のスロット一覧を返す。"""

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[dict[str, object]]:
        """指定スロットへ切り替え、未読応答を選んだ画面向けのイベントで返す。"""


MAX_BODY_BYTES = 256 * 1024
DEFAULT_CAMERA_SNAPSHOT_PATH = Path("/tmp/argos/camera-latest.jpg")
DEFAULT_UPLOAD_DIR = Path("/tmp/argos/uploads")
DEFAULT_UPLOAD_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_UPLOAD_KEEP = 50
FONT_SIZE_OPTIONS = {"small", "medium", "large", "xlarge"}
# 閲覧認証で使うCookie名。値には閲覧キーそのものを保持する。
VIEW_KEY_COOKIE = "argos_view_key"
LAYOUT_COOKIE = "argos_layout"
# URLの?layout=で指定できるレイアウト名。
LAYOUT_CHOICES = ("standard", "sp", "grid")
# アップロード画像のMIMEタイプと保存拡張子の対応。
UPLOAD_MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
# アップロード画像を配信するときの拡張子とMIMEタイプの対応。
UPLOAD_EXTENSION_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
TERMINAL_PROGRESS_AUDIO_PREFIX = "/api/terminal/progress-audio/"
# 通知ストリーム（/api/terminal/notices）を受け取れる端末が、音声の操作に付けるヘッダー。
NOTICE_LISTENER_HEADER = "X-Argos-Notice-Listener"
# 通知ストリームの生存確認の間隔。端末はこの数倍届かなければ、切れたとみなしてつなぎ直す。
NOTICE_KEEPALIVE_SECONDS = 15
TERMINAL_PROGRESS_CACHE_CONTROL = "private, max-age=31536000, immutable"


@dataclass(frozen=True)
class DashboardTlsConfig:
    """ダッシュボードのHTTPS設定。"""

    is_enabled: bool = False
    certificate_path: Path = Path("~/.config/argos/tls/dashboard.crt")
    key_path: Path = Path("~/.config/argos/tls/dashboard.key")


DEFAULT_DASHBOARD_TLS_CONFIG = DashboardTlsConfig()


def _status_labels_json() -> str:
    """状態の表示名の表を、画面のスクリプトへ埋め込める JSON にする。"""
    return json.dumps(STATUS_LABELS, ensure_ascii=True)


def _normalize_font_size(value: str) -> str:
    """ダッシュボードのフォントサイズ設定を正規化する。"""
    normalized = str(value or "").strip().lower()
    return normalized if normalized in FONT_SIZE_OPTIONS else "medium"


def _normalize_layout(value: str) -> str:
    """ダッシュボードのレイアウト設定を正規化する。"""
    normalized = str(value or "").strip().lower()
    if normalized in ("grid", "tiles", "tile"):
        return "grid"
    return "sp" if normalized in ("sp", "mobile") else "standard"



class DashboardServer:
    """ダッシュボード画面、API、SSEを別スレッドで提供する。"""

    def __init__(
        self,
        state: DashboardState,
        host: str,
        port: int,
        token: str,
        view_key: str = "",
        camera_snapshot_path: Path = DEFAULT_CAMERA_SNAPSHOT_PATH,
        gps_device_path: Path = DEFAULT_GPS_DEVICE_PATH,
        screensaver_seconds: float = 300.0,
        sp_notice_seconds: float = 8.0,
        default_font_size: str = "medium",
        default_layout: str = "standard",
        location_provider: str = "local",
        remote_location_url: str = "",
        remote_location_timeout_seconds: float = 2.0,
        remote_location_token: str = "",
        upload_dir: Path = DEFAULT_UPLOAD_DIR,
        upload_max_bytes: int = DEFAULT_UPLOAD_MAX_BYTES,
        upload_keep: int = DEFAULT_UPLOAD_KEEP,
        control_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        event_handler: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
        terminal_handler: Any | None = None,
        config_path: Path = Path("config.yaml"),
        tls: DashboardTlsConfig = DEFAULT_DASHBOARD_TLS_CONFIG,
        idle_url: str = "",
    ) -> None:
        """HTTPサーバー設定を保持する。"""
        self._state = state
        self._host = host
        self._port = port
        self._token = token
        self._view_key = view_key
        self._camera_snapshot_path = camera_snapshot_path
        self._gps_device_path = gps_device_path
        self._upload_dir = upload_dir
        self._upload_max_bytes = upload_max_bytes
        self._upload_keep = upload_keep
        self._screensaver_seconds = screensaver_seconds
        self._idle_url = idle_url
        self._sp_notice_seconds = sp_notice_seconds
        self._default_font_size = _normalize_font_size(default_font_size)
        self._default_layout = _normalize_layout(default_layout)
        self._location_provider = location_provider
        self._remote_location_url = remote_location_url
        self._remote_location_timeout_seconds = remote_location_timeout_seconds
        self._remote_location_token = remote_location_token
        self._control_handler = control_handler
        self._event_handler = event_handler
        self._terminal_handler = terminal_handler
        self._config_path = config_path
        self._tls = DashboardTlsConfig(
            is_enabled=tls.is_enabled,
            certificate_path=tls.certificate_path.expanduser(),
            key_path=tls.key_path.expanduser(),
        )
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        """起動済みサーバーのアドレスを返す。"""
        if self._server is None:
            return self._host, self._port
        return self._server.server_address

    def start(self) -> None:
        """HTTPサーバーをバックグラウンドで起動する。"""
        handler = _create_handler(
            self._state,
            self._token,
            self._view_key,
            self._camera_snapshot_path,
            self._gps_device_path,
            self._screensaver_seconds,
            self._default_font_size,
            self._default_layout,
            self._location_provider,
            self._remote_location_url,
            self._remote_location_timeout_seconds,
            self._remote_location_token,
            self._upload_dir,
            self._upload_max_bytes,
            self._upload_keep,
            self._control_handler,
            self._event_handler,
            self._terminal_handler,
            self._config_path,
            sp_notice_seconds=self._sp_notice_seconds,
            idle_url=self._idle_url,
        )
        context: ssl.SSLContext | None = None
        if self._tls.is_enabled:
            ensure_self_signed_certificate(
                self._tls.certificate_path,
                self._tls.key_path,
                self._host,
            )
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self._tls.certificate_path, self._tls.key_path)
        self._server = ThreadingHTTPServer((self._host, self._port), handler)
        if context is not None:
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        scheme = "https" if self._tls.is_enabled else "http"
        log.info("HDMIダッシュボード起動: %s://%s:%d", scheme, *self.address)

    def stop(self) -> None:
        """HTTPサーバーを停止する。"""
        close_console = getattr(self._terminal_handler, "close_console", None)
        if callable(close_console):
            close_console()
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._server = None
        self._thread = None


def _create_handler(
    state: DashboardState,
    token: str,
    view_key: str,
    camera_snapshot_path: Path,
    gps_device_path: Path = DEFAULT_GPS_DEVICE_PATH,
    screensaver_seconds: float = 300.0,
    default_font_size: str = "medium",
    default_layout: str = "standard",
    location_provider: str = "local",
    remote_location_url: str = "",
    remote_location_timeout_seconds: float = 2.0,
    remote_location_token: str = "",
    upload_dir: Path = DEFAULT_UPLOAD_DIR,
    upload_max_bytes: int = DEFAULT_UPLOAD_MAX_BYTES,
    upload_keep: int = DEFAULT_UPLOAD_KEEP,
    control_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    event_handler: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    terminal_handler: Any | None = None,
    config_path: Path = Path("config.yaml"),
    sp_notice_seconds: float = 8.0,
    idle_url: str = "",
) -> type[BaseHTTPRequestHandler]:
    """状態とトークンを束縛したHTTPハンドラーを作成する。"""

    class DashboardHandler(JsonRequestHandler):
        """ダッシュボードHTTPリクエストを処理する。"""

        def do_GET(self) -> None:
            """画面、状態、ヘルスチェック、SSEを返す。"""
            path = urlparse(self.path).path
            if path != "/api/health" and not self._require_view():
                return
            if path == "/":
                query = parse_qs(urlparse(self.path).query)
                open_settings = str(query.get("open", [""])[0]).strip().lower() == "settings"
                cookie = SimpleCookie(self.headers.get("Cookie", ""))
                layout_morsel = cookie.get(LAYOUT_COOKIE)
                cookie_layout = _normalize_layout(layout_morsel.value) if layout_morsel else None
                target_layout = cookie_layout if cookie_layout else default_layout
                # 自動配置の記録は初回の候補にとどめ、前回の手動選択を上書きしない。
                startup_layout = str(query.get("startup_layout", [""])[0]).strip().lower()
                if not cookie_layout and startup_layout in LAYOUT_CHOICES:
                    target_layout = startup_layout
                # キオスクなどから、Cookieや既定値より優先して表示するレイアウトを指定できる。
                requested_layout = str(query.get("layout", [""])[0]).strip().lower()
                if requested_layout in LAYOUT_CHOICES:
                    target_layout = requested_layout
                if open_settings and target_layout == "grid":
                    target_layout = "standard"
                if target_layout == "grid":
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/grid")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                self._send_html(target_layout)
            elif path in {"/settings", "/settings/"}:
                self._send_settings_html()
            elif path in {"/sp", "/sp/"}:
                self._send_html("sp")
            elif path in {"/grid", "/grid/"}:
                self._send_grid_html()
            elif path.startswith("/static/"):
                self._send_static_file(path)
            elif path == "/api/health":
                self._send_json({"status": "ok"})
            elif path == "/api/state":
                self._send_json(state.snapshot())
            elif path == "/api/location":
                self._send_json(
                    read_location(
                        location_provider,
                        gps_device_path,
                        remote_location_url,
                        remote_location_timeout_seconds,
                        remote_location_token,
                    )
                )
            elif path == "/api/config":
                if not self._require_token():
                    return
                try:
                    self._send_json(load_settings_form(config_path))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            elif path == "/api/config/audio-devices":
                if not self._require_token():
                    return
                self._send_json(list_audio_devices())
            elif path == "/api/stream":
                self._send_sse()
            elif path == "/api/terminal/console":
                query = parse_qs(urlparse(self.path).query)
                try:
                    offset = int(query.get("offset", ["0"])[0])
                except ValueError:
                    offset = -1
                self._handle_console({
                    "action": "read", "connection_id": query.get("connection_id", [""])[0], "offset": offset,
                })
            elif path == "/api/terminal/stream":
                self._serve_terminal_stream(terminal_handler)
            elif path == "/api/terminal/notices":
                if not self._require_token():
                    return
                if not callable(getattr(terminal_handler, "subscribe_notices", None)):
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._send_terminal_notices(terminal_handler)
            elif path == "/api/terminal/slots":
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._send_json(terminal_handler.list_slots())
            elif path == "/api/terminal/history":
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                query = parse_qs(urlparse(self.path).query)
                name = str(query.get("name", [""])[0]).strip()
                provider = str(query.get("provider", [""])[0]).strip()
                try:
                    if not name or not provider:
                        raise ValueError("スロット名とproviderが必要です")
                    response = terminal_handler.slot_history(name, provider)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(response)
            elif path.startswith(TERMINAL_PROGRESS_AUDIO_PREFIX):
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._send_terminal_progress_audio(path, terminal_handler)
            elif path == "/camera/latest.jpg":
                self._send_camera_snapshot()
            elif path.startswith("/uploads/"):
                self._send_upload(path)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            """Bearer認証付き更新APIを処理する。"""
            path = urlparse(self.path).path
            if path == "/api/terminal/console":
                if not self._require_token():
                    return
                try:
                    payload = self._read_json(MAX_BODY_BYTES)
                except ValueError as error:
                    self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
                    return
                self._handle_console(payload)
                return
            if path in {"/api/config/test-microphone", "/api/config/test-speaker"}:
                if not self._require_token():
                    return
                try:
                    payload = self._read_json(MAX_BODY_BYTES)
                    device = str(payload.get("device", "")).strip()
                    response = (
                        measure_microphone(device)
                        if path.endswith("test-microphone")
                        else play_speaker_test(device)
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                except (OSError, subprocess.SubprocessError):
                    log.exception("音声デバイスの動作確認に失敗しました")
                    self._send_json({"error": "音声デバイスを確認できませんでした"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                    return
                self._send_json(response)
                return
            if path == "/api/uploads":
                if not self._require_token():
                    return
                self._handle_upload()
                return
            if path in {"/api/terminal/slots/next", "/api/terminal/slots/previous"}:
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                is_next = path.endswith("/next")
                self._note_notice_listener(terminal_handler)
                if _accepts_event_stream(self.headers.get("Accept", "")) and callable(getattr(terminal_handler, "switch_slot_events", None)):
                    self._send_terminal_slot_switch(terminal_handler, is_next)
                    return
                self._send_json(terminal_handler.next_slot() if is_next else terminal_handler.previous_slot())
                return
            if path == "/api/terminal/slots/select":
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self._handle_terminal_slot_select(terminal_handler)
                return
            if path == "/api/terminal/turn":
                if not self._require_token():
                    return
                if terminal_handler is None:
                    self._send_json({"error": "端末APIは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                query = parse_qs(urlparse(self.path).query)
                slot_name = str(query.get("name", [""])[0]).strip()
                slot_provider = str(query.get("provider", [""])[0]).strip()
                if bool(slot_name) != bool(slot_provider):
                    self._send_json(
                        {"error": "スロット名とproviderは両方指定してください"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                self._note_notice_listener(terminal_handler)
                self._send_terminal_turn(
                    terminal_handler,
                    upload_max_bytes,
                    slot_name,
                    slot_provider,
                )
                return
            if path not in {"/api/events", "/api/control"}:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if not self._require_token():
                return
            try:
                payload = self._read_json(MAX_BODY_BYTES)
                if path == "/api/events":
                    response = _apply_event(state, payload)
                    if event_handler is not None:
                        event_handler(payload, response)
                    status = HTTPStatus.CREATED
                else:
                    response = self._apply_control(payload)
                    status = HTTPStatus.OK
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(response, status)

        def do_PUT(self) -> None:
            """Bearer認証付き設定保存APIを処理する。"""
            path = urlparse(self.path).path
            if path != "/api/config":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if not self._require_token():
                return
            try:
                payload = self._read_json(MAX_BODY_BYTES)
                changed = changed_setting_keys(config_path, payload.get("values"))
                backup_path = save_settings_form(config_path, payload.get("values"))
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            except OSError:
                log.exception("設定ファイルの保存に失敗しました")
                self._send_json({"error": "設定ファイルを保存できませんでした"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            runner_restart = needs_runner_restart(changed)
            message = "保存しました。反映にはARGOSの再起動が必要です。"
            if runner_restart:
                message += "エージェント関係の設定は、エージェントランナーの再起動も必要です。"
            self._send_json(
                {
                    "saved": True,
                    "restart_required": True,
                    "runner_restart_required": runner_restart,
                    "changed": changed,
                    "message": message,
                    "backup": backup_path.name,
                }
            )

        def _send_console_reply(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            """タブ移動で長時間ポーリングが中断されても異常ログにしない。"""
            try:
                self._send_json(payload, status)
            except (BrokenPipeError, ConnectionResetError):
                return

        def _handle_console(self, payload: object) -> None:
            """閲覧権限だけでシェル操作を許可せず、同一オリジンを確認する。"""
            if not self._require_token():
                return
            origin = self.headers.get("Origin", "")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                self._send_console_reply({"error": "端末操作の接続元が不正です"}, HTTPStatus.FORBIDDEN)
                return
            if terminal_handler is None or not hasattr(terminal_handler, "console_request"):
                self._send_console_reply({"error": "端末表示は無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            try:
                command = parse_console_command(payload)
                response = terminal_handler.console_request(command)
            except KeyError:
                self._send_console_reply({"error": "端末接続がありません"}, HTTPStatus.NOT_FOUND)
            except ValueError as error:
                self._send_console_reply({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except RuntimeError as error:
                self._send_console_reply({"error": str(error)}, HTTPStatus.CONFLICT)
            except (OSError, RequestException):
                self._send_console_reply({"error": "端末への接続が切れました"}, HTTPStatus.BAD_GATEWAY)
            else:
                self._send_console_reply(asdict(response))

        def log_message(self, format: str, *args: object) -> None:
            """標準HTTPログをアプリログへ流す。"""
            log.info("dashboard http: " + format, *args)

        def _view_request_authorized(self) -> bool:
            """閲覧キーがクエリ、Cookie、Bearerのいずれかで一致するか調べる。"""
            query_key = parse_qs(urlparse(self.path).query).get("key", [""])[0]
            if query_key and hmac.compare_digest(query_key, view_key):
                return True
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            morsel = cookie.get(VIEW_KEY_COOKIE)
            if morsel is not None and hmac.compare_digest(morsel.value, view_key):
                return True
            return bool(token) and bearer_header_matches(self.headers.get("Authorization", ""), token)

        def _require_view(self) -> bool:
            """閲覧系エンドポイントのアクセスキーを検証する。未設定なら常に許可する。"""
            if not view_key:
                return True
            if self._view_request_authorized():
                return True
            if urlparse(self.path).path.startswith("/api/"):
                self._send_json({"error": "アクセスキーが必要です"}, HTTPStatus.UNAUTHORIZED)
            else:
                self.send_error(HTTPStatus.UNAUTHORIZED, "Unauthorized")
            return False

        def _serve_terminal_stream(self, handler: Any) -> None:
            """端末からのストリーミングを、この接続を WebSocket に切り替えて受ける。"""
            if not self._require_token():
                return
            if handler is None or not callable(getattr(handler, "open_stream_turn", None)):
                self._send_json({"error": "端末のストリーミングは無効です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._note_notice_listener(handler)
            # 切り替えた後は HTTP として使わない。
            self.close_connection = True
            channel = ServerWebSocket.accept(self.rfile, self.connection, self.path, self.headers.items())
            log.info("dashboard websocket: %s %s", self.path, "accepted" if channel else "rejected")
            if channel is not None:
                serve_terminal_stream(channel, handler, _encode_audio_event_to_opus)

        def _claims_new_turn(self, handler: Any) -> bool:
            """送り直しの発話 ID が受け取り済みなら 409 を返して False を返す。ID が無ければ True。"""
            turn_id = self.headers.get("X-Argos-Turn-Id", "").strip()
            if not turn_id:
                return True
            if not is_valid_turn_id(turn_id):
                self._send_json({"error": "X-Argos-Turn-Id が不正です"}, HTTPStatus.BAD_REQUEST)
                return False
            claim = getattr(handler, "claim_turn_id", None)
            if callable(claim) and not claim(turn_id):
                self._send_json({"error": "この発話は受け取り済みです"}, HTTPStatus.CONFLICT)
                return False
            return True

        def _require_token(self) -> bool:
            """更新系APIのBearer認証を検証する。"""
            if not token:
                self._send_json({"error": "ARGOS_DASHBOARD_TOKEN が未設定です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return False
            if not bearer_header_matches(self.headers.get("Authorization", ""), token):
                self._send_json({"error": "認証に失敗しました"}, HTTPStatus.UNAUTHORIZED)
                return False
            return True

        def _apply_control(self, payload: dict[str, Any]) -> dict[str, Any]:
            """ダッシュボード操作をARGOS本体へ渡す。"""
            if control_handler is None:
                raise ValueError("コントロールAPIは無効です")
            _required_text(payload, "action", 40)
            return control_handler(payload)

        def _send_html(self, layout: str) -> None:
            """ダッシュボードHTMLを返す。"""
            html_text = files("argos.services.dashboard.static").joinpath("dashboard.html").read_text(encoding="utf-8")
            html_text = html_text.replace("__ARGOS_DASHBOARD_TOKEN__", json.dumps(token, ensure_ascii=False))
            html_text = html_text.replace("__ARGOS_DASHBOARD_SCREENSAVER_SECONDS__", json.dumps(screensaver_seconds))
            html_text = html_text.replace("__ARGOS_DASHBOARD_SP_NOTICE_SECONDS__", json.dumps(sp_notice_seconds))
            html_text = html_text.replace("__ARGOS_DASHBOARD_DEFAULT_FONT_SIZE__", json.dumps(_normalize_font_size(default_font_size)))
            html_text = html_text.replace("__ARGOS_DASHBOARD_LAYOUT__", json.dumps(layout))
            html_text = html_text.replace("__ARGOS_STATUS_LABELS__", _status_labels_json())
            html_text = html_text.replace(
                "__ARGOS_IDLE_CONFIG__",
                json.dumps({"url": idle_url, "timeoutMs": screensaver_seconds * 1000}, ensure_ascii=True).replace("<", "\\u003c"),
            )
            html = html_text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            # 更新後の操作UIが端末ごとのブラウザキャッシュに残らないようにする。
            self.send_header("Cache-Control", "no-store")
            if view_key:
                # クエリキーで入った端末が以降キーなしで再読込できるようCookieを配る。
                self.send_header(
                    "Set-Cookie",
                    f"{VIEW_KEY_COOKIE}={view_key}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000",
                )
            self.end_headers()
            self.wfile.write(html)

        def _send_settings_html(self) -> None:
            """初心者向け設定画面を返す。"""
            self._send_static_html("settings.html")

        def _send_grid_html(self) -> None:
            """ローカルスロットを一覧操作するタイル画面を返す。"""
            self._send_static_html("grid.html")

        def _send_static_html(self, filename: str) -> None:
            """トークンを埋め込んだ静的HTMLをキャッシュせず返す。"""
            html_text = files("argos.services.dashboard.static").joinpath(filename).read_text(
                encoding="utf-8",
            )
            html_text = html_text.replace(
                "__ARGOS_DASHBOARD_TOKEN__",
                json.dumps(token, ensure_ascii=False),
            )
            html_text = html_text.replace("__ARGOS_STATUS_LABELS__", _status_labels_json())
            html_text = html_text.replace(
                "__ARGOS_IDLE_CONFIG__",
                json.dumps({"url": idle_url, "timeoutMs": screensaver_seconds * 1000}, ensure_ascii=True).replace("<", "\\u003c"),
            )
            html = html_text.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            if view_key:
                self.send_header(
                    "Set-Cookie",
                    f"{VIEW_KEY_COOKIE}={view_key}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000",
                )
            self.end_headers()
            self.wfile.write(html)

        def _send_static_file(self, path: str) -> None:
            """static ディレクトリ内の静的ファイルを返す。"""
            filename = path.replace("/static/", "", 1)
            if ".." in filename or filename.startswith("/") or filename.startswith("."):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            try:
                content = files("argos.services.dashboard.static").joinpath(filename).read_bytes()
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            mime_type = "application/octet-stream"
            if filename.endswith(".html"):
                mime_type = "text/html; charset=utf-8"
            elif filename.endswith(".js"):
                mime_type = "application/javascript; charset=utf-8"
            elif filename.endswith(".css"):
                mime_type = "text/css; charset=utf-8"
            elif filename.endswith(".png"):
                mime_type = "image/png"
            elif filename.endswith(".jpg") or filename.endswith(".jpeg"):
                mime_type = "image/jpeg"

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _send_camera_snapshot(self) -> None:
            """最新のカメラ静止画を返す。"""
            try:
                image = camera_snapshot_path.read_bytes()
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(image)))
            self.end_headers()
            self.wfile.write(image)

        def _handle_upload(self) -> None:
            """通知用画像を受け取り、保存してURLを返す。"""
            content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            extension = UPLOAD_MIME_EXTENSIONS.get(content_type)
            if extension is None:
                self._send_json({"error": "対応していない画像形式です"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"error": "Content-Length が不正です"}, HTTPStatus.BAD_REQUEST)
                return
            if length <= 0 or length > upload_max_bytes:
                self._send_json({"error": "画像サイズが不正です"}, HTTPStatus.BAD_REQUEST)
                return
            data = self.rfile.read(length)
            name = f"{uuid.uuid4().hex}{extension}"
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / name).write_bytes(data)
            _prune_uploads(upload_dir, upload_keep)
            self._send_json({"url": f"/uploads/{name}"}, HTTPStatus.CREATED)

        def _send_upload(self, path: str) -> None:
            """アップロード済みの通知画像を配信する。"""
            name = path.replace("/uploads/", "", 1)
            if not name or "/" in name or ".." in name or name.startswith("."):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            file_path = upload_dir / name
            try:
                content = file_path.read_bytes()
            except (FileNotFoundError, IsADirectoryError, OSError):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            mime_type = UPLOAD_EXTENSION_MIMES.get(file_path.suffix.lower(), "application/octet-stream")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _send_terminal_progress_audio(self, path: str, handler: Any) -> None:
            """内容ハッシュで登録された短い進捗音声を長期キャッシュ可能に配信する。"""
            filename = path.removeprefix(TERMINAL_PROGRESS_AUDIO_PREFIX)
            asset_id = filename.removesuffix(".wav")
            if not filename.endswith(".wav") or len(asset_id) != 64 or any(
                character not in "0123456789abcdef" for character in asset_id
            ):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            wav_data = handler.progress_audio(asset_id)
            if wav_data is None:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            etag = f'"{asset_id}"'
            status = HTTPStatus.NOT_MODIFIED if self.headers.get("If-None-Match") == etag else HTTPStatus.OK
            self.send_response(status)
            self.send_header("Cache-Control", TERMINAL_PROGRESS_CACHE_CONTROL)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Authorization, Cookie")
            if status == HTTPStatus.OK:
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_data)))
            self.end_headers()
            if status == HTTPStatus.OK:
                self.wfile.write(wav_data)

        def _note_notice_listener(self, handler: Any) -> None:
            """通知を受け取れる端末（X-Argos-Notice-Listener）からの音声の操作なら、ARGOSから鳴らす音を端末へ向ける。"""
            if self.headers.get(NOTICE_LISTENER_HEADER, "").strip() != "1":
                return
            use_terminal_speech = getattr(handler, "use_terminal_speech", None)
            if callable(use_terminal_speech):
                use_terminal_speech()

        def _send_terminal_notices(self, handler: Any) -> None:
            """ARGOSから鳴らす音を、つながっている間ずっと端末へSSEで送る。"""
            listener = handler.subscribe_notices()
            wants_opus = self.headers.get("X-Argos-Audio", "").strip().lower() == "opus"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(b"event: ready\ndata: {}\n\n")
                self.wfile.flush()
                while True:
                    try:
                        event = listener.get(timeout=NOTICE_KEEPALIVE_SECONDS)
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    else:
                        if wants_opus:
                            event = _encode_audio_event_to_opus(event)
                        body = json.dumps(event, ensure_ascii=False).encode("utf-8")
                        self.wfile.write(b"event: notice\ndata: " + body + b"\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            finally:
                handler.unsubscribe_notices(listener)

        def _send_sse(self) -> None:
            """状態更新をServer-Sent Eventsで配信する。"""
            subscriber = state.subscribe()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(b"event: ready\ndata: {}\n\n")
                self.wfile.flush()
                while True:
                    try:
                        revision = subscriber.get(timeout=15)
                        body = json.dumps({"revision": revision}).encode("utf-8")
                        self.wfile.write(b"event: update\ndata: " + body + b"\n\n")
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            finally:
                state.unsubscribe(subscriber)

        def _terminal_events(self, handler: TerminalTurnHandler, source: tuple[bytes | None, str | None], want_audio: bool, target: tuple[str, str]) -> Iterator[dict[str, object]]:
            """端末へ送信済みの入力はエージェントへ二度送らない。"""
            wav_bytes, text_input = source
            slot_name, slot_provider = target
            mode = parse_qs(urlparse(self.path).query).get("input_mode", ["prompt"])[0]
            if mode == "observe":
                return handler.observe_turn(text_input or "", want_audio, slot_name, slot_provider)
            if mode == "background":
                return handler.background_turn(text_input or "", want_audio, slot_name, slot_provider)
            if slot_name and slot_provider:
                return handler.process_turn(wav_bytes, text=text_input, want_audio=want_audio, slot_name=slot_name, slot_provider=slot_provider)
            return handler.process_turn(wav_bytes, text=text_input, want_audio=want_audio)

        def _validate_terminal_input(self, handler: TerminalTurnHandler, text_input: str | None) -> bool:
            """未対応の観測要求を通常入力へ変換せず拒否する。"""
            input_mode = parse_qs(urlparse(self.path).query).get("input_mode", ["prompt"])[0]
            if input_mode not in {"prompt", "observe", "background"} or (input_mode != "prompt" and text_input is None):
                self._send_json({"error": "入力方式が不正です"}, HTTPStatus.BAD_REQUEST)
                return False
            if input_mode == "observe" and not callable(getattr(handler, "observe_turn", None)):
                self._send_json({"error": "接続先は端末回答の取得に未対応です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return False
            if input_mode == "background" and not callable(getattr(handler, "background_turn", None)):
                self._send_json({"error": "接続先は子の回答取得に未対応です"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return False
            return True

        def _start_terminal_response(self) -> None:
            """有限の会話ストリームだけはEOFで完了を通知する。"""
            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

        def _send_terminal_turn(
            self,
            handler: Any,
            max_bytes: int,
            slot_name: str = "",
            slot_provider: str = "",
        ) -> None:
            """端末ターンを受け取り、STT/直接テキスト→エージェント→(TTS)結果をSSEで返す。

            入力形式はリクエストの Content-Type で決まる。
              - ``audio/wav``（既定）: 録音WAV
              - ``audio/ogg`` / ``audio/opus``: Ogg Opus（WAVへデコード）
              - ``audio/mp4`` / ``audio/webm``: ブラウザ録音（WAVへデコード）
              - ``text/plain``: テキストをそのままエージェントへ（STTスキップ）
            出力に音声を含めるかは Accept ヘッダでネゴシエートする。
              - ``text/plain`` のみを要求 → 音声を返さずテキストのみ（母艦も端末も読み上げない）
              - それ以外（既定）→ 従来通り音声チャンクも返す。コーデックは ``X-Argos-Audio`` を尊重
            """
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"error": "Content-Length が不正です"}, HTTPStatus.BAD_REQUEST)
                return
            if length <= 0 or length > max_bytes:
                self._send_json({"error": "入力サイズが不正です"}, HTTPStatus.BAD_REQUEST)
                return
            body = self.rfile.read(length)
            content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            # Accept にテキストのみが指定されていれば、応答音声（TTS）を省く。
            want_audio = not _accepts_text_only(self.headers.get("Accept", ""))
            text_input: str | None = None
            wav_bytes: bytes | None = None
            if content_type == "text/plain":
                try:
                    text_input = body.decode("utf-8")
                except UnicodeDecodeError:
                    self._send_json({"error": "テキストのデコードに失敗しました"}, HTTPStatus.BAD_REQUEST)
                    return
            elif content_type in {"audio/ogg", "audio/opus", "audio/mp4", "video/mp4", "audio/webm"}:
                try:
                    wav_bytes = decode_audio_to_wav(body)
                except OpusCodecError as exc:
                    log.warning("端末ターンのブラウザ音声デコードに失敗しました: %s", exc)
                    self._send_json({"error": "音声デコードに失敗しました"}, HTTPStatus.BAD_REQUEST)
                    return
            elif content_type in {"", "audio/wav", "audio/x-wav"}:
                wav_bytes = body
            else:
                self._send_json({"error": "対応していない入力形式です"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            if not self._validate_terminal_input(handler, text_input):
                return
            if not self._claims_new_turn(handler):
                return
            # 1ターン分の有限ストリームなので、返し終えたら接続を閉じてEOFを通知する。
            self._start_terminal_response()
            self._write_terminal_events(
                lambda: self._terminal_events(handler, (wav_bytes, text_input), want_audio, (slot_name, slot_provider)),
                want_audio,
                "端末ターン処理",
            )

        def _send_terminal_slot_switch(self, handler: Any, is_next: bool) -> None:
            """端末からのスロット切替を行い、切替の案内と未読応答をSSEで返す。"""
            want_audio = not _accepts_text_only(self.headers.get("Accept", ""))
            self._start_terminal_response()
            self._write_terminal_events(lambda: handler.switch_slot_events(is_next, want_audio), want_audio, "端末のスロット切替")

        def _handle_terminal_slot_select(self, handler: SlotSelectHandler) -> None:
            """スロットを選ぶ。未読を受け取ると言った画面にはSSEで、ほかにはJSONで返す。"""
            try:
                payload = self._read_json(MAX_BODY_BYTES)
                name = str(payload.get("name", "")).strip()
                provider = str(payload.get("provider", "")).strip()
                if not name or not provider:
                    raise ValueError("スロット名とproviderが必要です")
                if payload.get("receive_unread") is True:
                    self._send_terminal_slot_select(handler, name, provider)
                    return
                response = handler.select_slot(name, provider)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(response)

        def _send_terminal_slot_select(self, handler: SlotSelectHandler, name: str, provider: str) -> None:
            """画面で選んだスロットへ切り替え、未読応答を選んだ画面へSSEで返す。"""
            want_audio = not _accepts_text_only(self.headers.get("Accept", ""))
            self._start_terminal_response()
            self._write_terminal_events(lambda: handler.select_slot_events(name, provider, want_audio), want_audio, "画面のスロット選択")

        def _write_terminal_events(self, events: Callable[[], Iterable[dict[str, Any]]], want_audio: bool, purpose: str) -> None:
            """端末向けのイベントを順にSSEで書き出す。途中の失敗はerrorイベントで知らせる。

            イベントを作る処理（エージェント呼び出し・音声合成）も、応答ヘッダを送った後に動くため、
            その失敗もここで受けてerrorイベントにする。
            """
            # X-Argos-Audio: opus のとき、応答音声チャンクをOpusへ変換して返す。
            wants_opus = want_audio and self.headers.get("X-Argos-Audio", "").strip().lower() == "opus"
            try:
                for event in events():
                    if wants_opus:
                        event = _encode_audio_event_to_opus(event)
                    name = str(event.get("event", "message"))
                    body = json.dumps(event, ensure_ascii=False).encode("utf-8")
                    self.wfile.write(f"event: {name}\ndata: ".encode("utf-8") + body + b"\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                log.exception("%sでエラーが発生しました", purpose)
                try:
                    body = json.dumps({"event": "error", "message": "内部エラー"}, ensure_ascii=False).encode("utf-8")
                    self.wfile.write(b"event: error\ndata: " + body + b"\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return

    return DashboardHandler


def _accepts_event_stream(accept: str) -> bool:
    """AcceptヘッダがSSE（``text/event-stream``）を求めているか判定する。"""
    return any(part.split(";")[0].strip().lower() == "text/event-stream" for part in accept.split(","))


def _accepts_text_only(accept: str) -> bool:
    """Acceptヘッダが音声を含まずテキストのみを要求しているか判定する。

    ``text/plain`` や ``text/event-stream`` などテキスト系だけが指定され、
    ``*/*`` や ``audio/*`` を含まないときに True を返す。ヘッダ未指定や ``*/*``
    を含む場合は従来通り音声も返す（False）。端末クライアントは Accept を
    指定しない（requests既定は ``*/*``）ため、既存の音声ターンは影響を受けない。
    """
    types = [part.split(";")[0].strip().lower() for part in accept.split(",") if part.strip()]
    if not types:
        return False
    if any(t == "*/*" or t.startswith("audio/") for t in types):
        return False
    return all(t.startswith("text/") for t in types)


def _encode_audio_event_to_opus(event: dict[str, Any]) -> dict[str, Any]:
    """audioイベントのWAVペイロードをOgg Opusへ変換する。失敗時はWAVのまま返す。

    音声を持たないイベント（text・progress・done など）は変換せずにそのまま返す。
    変換するたびにffmpegを起動するため、音声のないイベントを渡すと失敗のうえ時間もかかる。
    """
    if event.get("event") not in {"audio", "notice"} or event.get("format") != "wav":
        return event
    try:
        wav = base64.b64decode(str(event.get("data", "")))
        opus = encode_wav_to_opus(wav)
    except (OpusCodecError, ValueError):
        log.exception("応答音声のOpusエンコードに失敗したためWAVのまま返します")
        return event
    converted = dict(event)
    converted["format"] = "opus"
    converted["data"] = base64.b64encode(opus).decode("ascii")
    return converted


def _apply_event(state: DashboardState, payload: dict[str, Any]) -> dict[str, Any]:
    """外部表示イベントを状態へ反映する。"""
    event_type = _required_text(payload, "type", 40)
    if event_type == "notification":
        display = _optional_text(payload, "display", 20) or "toast"
        if display not in {"toast", "center"}:
            raise ValueError(f"無効な display です: {display}")
        # target（宛先ラベル）は将来の一斉通知向け。本体は受理して無視する。
        notification_id = state.add_notification(
            title=_required_text(payload, "title", 120),
            text=_optional_text(payload, "text", 2000),
            source=_optional_text(payload, "source", 80),
            look=NotificationLook(
                priority=_optional_text(payload, "priority", 20) or "normal",
                image_url=_optional_text(payload, "image_url", 2000),
                link_url=_optional_text(payload, "link_url", 2000),
                display=display,
                duration_seconds=_optional_number(payload, "duration_seconds"),
            ),
            # speak を指定した通知は、外部通知の処理が読み上げを決める（通知の読み上げとの二重読みを防ぐ）。
            speech=NotificationSpeech(sender_speaks="speak" in payload),
        )
        return {"id": notification_id}
    if event_type == "clear_center_alert":
        state.clear_center_alert()
        return {"status": "cleared"}
    if event_type in {"user_message", "agent_message"}:
        role = "user" if event_type == "user_message" else "assistant"
        message_id = state.add_message(role, _required_text(payload, "text", 8000))
        return {"id": message_id}
    if event_type == "status":
        state.set_status(_required_text(payload, "code", 40), _required_text(payload, "label", 80))
        return {"status": "updated"}
    if event_type == "clear_notifications":
        state.clear_notifications()
        return {"status": "cleared"}
    if event_type == "overlay":
        target_slot = _optional_text(payload, "target_slot", 20) or "right"
        if target_slot not in {"center", "right"}:
            raise ValueError(f"無効な target_slot です: {target_slot}")
        state.push_overlay(
            target_slot,
            OverlayContent(
                type=_required_text(payload, "overlay_type", 40),
                title=_required_text(payload, "title", 120),
                content=_optional_text(payload, "content", 64000),
                url=_optional_text(payload, "url", 2000),
                options=payload.get("options"),
            ),
            replace_top=bool(payload.get("replace_top", False)),
        )
        return {"status": "overlay_updated"}
    if event_type == "clear_overlay":
        target_slot = _optional_text(payload, "target_slot", 20) or "all"
        if target_slot not in {"center", "right", "all"}:
            raise ValueError(f"無効な target_slot です: {target_slot}")
        # all_layers が真なら、重なった表示をすべて消す（「全部消して」）。
        state.pop_overlay(target_slot, all_layers=payload.get("all_layers") is True)
        return {"status": "overlay_cleared"}
    if event_type == "swap_slots":
        state.swap_slots()
        return {"status": "slots_swapped"}
    raise ValueError(f"未対応のイベント種別です: {event_type}")


def _required_text(payload: dict[str, Any], key: str, max_length: int) -> str:
    """必須文字列を検証して返す。"""
    value = _optional_text(payload, key, max_length)
    if not value:
        raise ValueError(f"{key} は必須です")
    return value


def _optional_text(payload: dict[str, Any], key: str, max_length: int) -> str:
    """任意文字列を検証して返す。"""
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key} は文字列で指定してください")
    if len(value) > max_length:
        raise ValueError(f"{key} が長すぎます")
    return value


def _optional_number(payload: dict[str, Any], key: str, default: float = 0.0) -> float:
    """任意の非負数を検証して返す。"""
    if key not in payload:
        return default
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} は数値で指定してください")
    if value < 0:
        raise ValueError(f"{key} は0以上で指定してください")
    return float(value)


def _prune_uploads(directory: Path, keep: int) -> None:
    """アップロード画像を新しい順に keep 件だけ残し、古いものを削除する。"""
    if keep <= 0:
        return
    try:
        entries = [entry for entry in directory.iterdir() if entry.is_file()]
    except OSError:
        return
    entries.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
    for stale in entries[keep:]:
        try:
            stale.unlink()
        except OSError:
            continue
