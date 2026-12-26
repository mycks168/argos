"""ダッシュボードの画面・静的ファイル・状態・現在地・カメラの受け口。"""

from __future__ import annotations

import json
import queue
from http import HTTPStatus
from http.cookies import SimpleCookie
from importlib.resources import files

from argos.services.dashboard.location import read_location
from argos.services.dashboard.page_layout import choose_layout
from argos.services.dashboard.request_base import NO_STORE, DashboardRequestBase
from argos.services.dashboard.status_labels import STATUS_LABELS

STATIC_PACKAGE = "argos.services.dashboard.static"
LAYOUT_COOKIE = "argos_layout"
# 状態の更新を待つ間隔。届かなければ生存確認を送る
STATE_KEEPALIVE_SECONDS = 15
MILLISECONDS_PER_SECOND = 1000
STATIC_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def status_labels_json() -> str:
    """状態の表示名の表を、画面のスクリプトへ埋め込める JSON にする。"""
    return json.dumps(STATUS_LABELS, ensure_ascii=True)


class PageRoutes(DashboardRequestBase):
    """画面と閲覧系の API。"""

    def _send_index(self) -> None:
        """トップの画面を返す。Cookie・クエリ・既定値からレイアウトを選び、グリッドなら移動させる。"""
        layout_morsel = SimpleCookie(self.headers.get("Cookie", "")).get(LAYOUT_COOKIE)
        layout = choose_layout(
            cookie_layout=layout_morsel.value if layout_morsel else None,
            default_layout=self.context.config.view.default_layout,
            startup_layout=self._query("startup_layout").strip().lower(),
            requested_layout=self._query("layout").strip().lower(),
            is_opening_settings=self._query("open").strip().lower() == "settings",
        )
        if layout == "grid":
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", "/grid")
            self.send_header("Cache-Control", NO_STORE)
            self.end_headers()
            return
        self._send_dashboard_html(layout)

    def _send_sp(self) -> None:
        """スマホ向けの画面を返す。"""
        self._send_dashboard_html("sp")

    def _send_settings(self) -> None:
        """初心者向け設定画面を返す。"""
        self._send_static_html("settings.html")

    def _send_grid(self) -> None:
        """ローカルスロットを一覧操作するタイル画面を返す。"""
        self._send_static_html("grid.html")

    def _embed_common(self, html_text: str) -> str:
        """どの画面にも埋め込む値（トークン・状態の表示名・待機画面の設定）を入れる。"""
        view = self.context.config.view
        idle_config = {"url": view.idle_url, "timeoutMs": view.screensaver_seconds * MILLISECONDS_PER_SECOND}
        return (
            html_text.replace("__ARGOS_DASHBOARD_TOKEN__", json.dumps(self.context.config.token, ensure_ascii=False))
            .replace("__ARGOS_STATUS_LABELS__", status_labels_json())
            .replace("__ARGOS_IDLE_CONFIG__", json.dumps(idle_config, ensure_ascii=True).replace("<", "\\u003c"))
        )

    def _send_dashboard_html(self, layout: str) -> None:
        """ダッシュボードHTMLを返す。"""
        view = self.context.config.view
        html_text = files(STATIC_PACKAGE).joinpath("dashboard.html").read_text(encoding="utf-8")
        html_text = (
            html_text.replace("__ARGOS_DASHBOARD_SCREENSAVER_SECONDS__", json.dumps(view.screensaver_seconds))
            .replace("__ARGOS_DASHBOARD_SP_NOTICE_SECONDS__", json.dumps(view.sp_notice_seconds))
            .replace("__ARGOS_DASHBOARD_DEFAULT_FONT_SIZE__", json.dumps(view.default_font_size))
            .replace("__ARGOS_DASHBOARD_LAYOUT__", json.dumps(layout))
        )
        self._send_html_page(self._embed_common(html_text))

    def _send_static_html(self, filename: str) -> None:
        """トークンを埋め込んだ静的HTMLをキャッシュせず返す。"""
        html_text = files(STATIC_PACKAGE).joinpath(filename).read_text(encoding="utf-8")
        self._send_html_page(self._embed_common(html_text))

    def _send_static_file(self) -> None:
        """static ディレクトリ内の静的ファイルを返す。"""
        filename = self._request_path().replace("/static/", "", 1)
        if ".." in filename or filename.startswith(("/", ".")):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            content = files(STATIC_PACKAGE).joinpath(filename).read_bytes()
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        suffix = filename[filename.rfind(".") :].lower() if "." in filename else ""
        self._send_body(content, STATIC_MIME_TYPES.get(suffix, "application/octet-stream"))

    def _send_health(self) -> None:
        """生存確認に答える。"""
        self._send_json({"status": "ok"})

    def _send_state(self) -> None:
        """画面へ配る表示状態を返す。"""
        self._send_json(self.context.state.snapshot())

    def _send_location(self) -> None:
        """地図に出す現在地を返す。"""
        source = self.context.config.location
        self._send_json(
            read_location(source.provider, source.gps_device_path, source.remote_url, source.remote_timeout_seconds, source.remote_token)
        )

    def _send_camera_snapshot(self) -> None:
        """最新のカメラ静止画を返す。"""
        try:
            image = self.context.config.camera_snapshot_path.read_bytes()
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self._send_body(image, "image/jpeg", headers=[("Cache-Control", NO_STORE)])

    def _send_state_stream(self) -> None:
        """状態の更新を Server-Sent Events で配る。"""
        state = self.context.state
        subscriber = state.subscribe()
        self._start_event_stream()
        try:
            self._write_event("ready", {})
            while True:
                try:
                    revision = subscriber.get(timeout=STATE_KEEPALIVE_SECONDS)
                except queue.Empty:
                    self._write_keepalive()
                else:
                    self._write_event("update", {"revision": revision})
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            state.unsubscribe(subscriber)
