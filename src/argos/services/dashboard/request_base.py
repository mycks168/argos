"""ダッシュボードの HTTP の受け口の共通部分（設定の受け渡し・認証・本文の送り方）。"""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlparse

from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.terminal_gateway import TerminalGateway
from argos.services.http_base import JsonRequestHandler, bearer_header_matches

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 256 * 1024
# 閲覧認証で使うCookie名。値には閲覧キーそのものを保持する。
VIEW_KEY_COOKIE = "argos_view_key"
# 閲覧キーの Cookie を残す期間（1年）
VIEW_KEY_COOKIE_MAX_AGE_SECONDS = 365 * 24 * 60 * 60
NO_STORE = "no-store"
TERMINAL_UNAVAILABLE = "端末APIは無効です"


@dataclass(frozen=True)
class DashboardContext:
    """受け口が使う、表示状態・サーバーの設定・ARGOS 本体の口。"""

    state: DashboardState
    config: DashboardServerConfig
    handlers: DashboardHandlers


class DashboardRequestBase(JsonRequestHandler):
    """ダッシュボードの受け口の共通部分。context は受け口を作るときにクラスへ入れる。"""

    context: DashboardContext

    def log_message(self, format: str, *args: object) -> None:
        """標準HTTPログをアプリログへ流す。"""
        log.info("dashboard http: " + format, *args)

    def _request_path(self) -> str:
        """要求の URL のパス（クエリを除く）を返す。"""
        return urlparse(self.path).path

    def _query(self, name: str, default: str = "") -> str:
        """URL のクエリの値を1つ返す。"""
        return str(parse_qs(urlparse(self.path).query).get(name, [default])[0])

    def _header(self, name: str) -> str:
        """要求のヘッダーの値を、前後の空白を除いて返す。"""
        return self.headers.get(name, "").strip()

    def _view_request_authorized(self) -> bool:
        """閲覧キーがクエリ、Cookie、Bearerのいずれかで一致するか調べる。"""
        view_key = self.context.config.view.view_key
        query_key = self._query("key")
        if query_key and hmac.compare_digest(query_key, view_key):
            return True
        morsel = SimpleCookie(self.headers.get("Cookie", "")).get(VIEW_KEY_COOKIE)
        if morsel is not None and hmac.compare_digest(morsel.value, view_key):
            return True
        token = self.context.config.token
        return bool(token) and bearer_header_matches(self.headers.get("Authorization", ""), token)

    def _require_view(self) -> bool:
        """閲覧系エンドポイントのアクセスキーを検証する。未設定なら常に許可する。"""
        if not self.context.config.view.view_key or self._view_request_authorized():
            return True
        if self._request_path().startswith("/api/"):
            self._send_json({"error": "アクセスキーが必要です"}, HTTPStatus.UNAUTHORIZED)
        else:
            self.send_error(HTTPStatus.UNAUTHORIZED, "Unauthorized")
        return False

    def _require_token(self) -> bool:
        """更新系APIのBearer認証を検証する。"""
        token = self.context.config.token
        if not token:
            self._send_json({"error": "ARGOS_DASHBOARD_TOKEN が未設定です"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return False
        if not bearer_header_matches(self.headers.get("Authorization", ""), token):
            self._send_json({"error": "認証に失敗しました"}, HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def _terminal(self, unavailable_message: str = TERMINAL_UNAVAILABLE) -> TerminalGateway | None:
        """端末 API の口を返す。口がなければ 503 を返して None を返す。"""
        terminal = self.context.handlers.terminal
        if terminal is None:
            self._send_json({"error": unavailable_message}, HTTPStatus.SERVICE_UNAVAILABLE)
        return terminal

    def _send_body(
        self,
        content: bytes,
        content_type: str,
        *,
        headers: Sequence[tuple[str, str]] = (),
        status: HTTPStatus = HTTPStatus.OK,
    ) -> None:
        """本文をそのまま返す。"""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def _send_html_page(self, html_text: str) -> None:
        """画面の HTML をキャッシュさせずに返す。閲覧キーがあれば Cookie で配る。"""
        # 更新後の操作UIが端末ごとのブラウザキャッシュに残らないようにする。
        headers = [("Cache-Control", NO_STORE)]
        view_key = self.context.config.view.view_key
        if view_key:
            # クエリキーで入った端末が以降キーなしで再読込できるようCookieを配る。
            cookie = f"{VIEW_KEY_COOKIE}={view_key}; Path=/; HttpOnly; SameSite=Lax; Max-Age={VIEW_KEY_COOKIE_MAX_AGE_SECONDS}"
            headers.append(("Set-Cookie", cookie))
        self._send_body(html_text.encode("utf-8"), "text/html; charset=utf-8", headers=headers)

    def _start_event_stream(self, *, is_finite: bool = False) -> None:
        """SSE の応答ヘッダーを送る。有限のストリームは、返し終えたら接続を閉じて EOF で終わりを知らせる。"""
        if is_finite:
            self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close" if is_finite else "keep-alive")
        self.end_headers()

    def _write_event(self, name: str, payload: Mapping[str, object]) -> None:
        """SSE のイベントを1つ書いて送り出す。payload に id があれば、SSE の id 欄にも書く。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        id_line = f"id: {payload['id']}\n" if "id" in payload else ""
        self.wfile.write(f"{id_line}event: {name}\ndata: ".encode("utf-8") + body + b"\n\n")
        self.wfile.flush()

    def _write_keepalive(self) -> None:
        """SSE の生存確認のコメント行を送る。"""
        self.wfile.write(b": keepalive\n\n")
        self.wfile.flush()
