"""ダッシュボードの HTTP の受け口。パスの表で、メソッドごとの処理へ振り分ける。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus

from argos.services.dashboard.page_routes import PageRoutes
from argos.services.dashboard.request_base import DashboardContext
from argos.services.dashboard.settings_routes import SettingsRoutes
from argos.services.dashboard.terminal_routes import (
    TERMINAL_PROGRESS_AUDIO_PREFIX,
    TerminalRoutes,
)
from argos.services.dashboard.upload_routes import UploadRoutes

HEALTH_PATH = "/api/health"


class DashboardRequestHandler(PageRoutes, UploadRoutes, SettingsRoutes, TerminalRoutes):
    """ダッシュボードの画面・API・SSE の受け口。"""

    def do_GET(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
        """画面、状態、ヘルスチェック、SSEを返す。生存確認のほかは閲覧キーを確かめる。"""
        if self._request_path() != HEALTH_PATH and not self._require_view():
            return
        self._dispatch(GET_ROUTES, GET_PREFIX_ROUTES)

    def do_POST(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
        """Bearer認証付き更新APIを処理する。"""
        self._dispatch(POST_ROUTES, ())

    def do_PUT(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
        """Bearer認証付き設定保存APIを処理する。"""
        self._dispatch(PUT_ROUTES, ())

    def _dispatch(self, routes: Mapping[str, Route], prefix_routes: Sequence[tuple[str, Route]]) -> None:
        """パスに合う処理を呼ぶ。完全一致を先に、なければ前方一致で探し、どれもなければ 404 を返す。"""
        path = self._request_path()
        route = routes.get(path) or next((action for prefix, action in prefix_routes if path.startswith(prefix)), None)
        if route is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        route(self)


Route = Callable[[DashboardRequestHandler], None]


def _paths(paths: Sequence[str], route: Route) -> dict[str, Route]:
    """末尾のスラッシュの有無など、同じ処理へ向ける複数のパスをまとめる。"""
    return dict.fromkeys(paths, route)


GET_ROUTES: dict[str, Route] = {
    "/": DashboardRequestHandler._send_index,
    **_paths(("/settings", "/settings/"), DashboardRequestHandler._send_settings),
    **_paths(("/sp", "/sp/"), DashboardRequestHandler._send_sp),
    **_paths(("/grid", "/grid/"), DashboardRequestHandler._send_grid),
    HEALTH_PATH: DashboardRequestHandler._send_health,
    "/api/state": DashboardRequestHandler._send_state,
    "/api/location": DashboardRequestHandler._send_location,
    "/api/config": DashboardRequestHandler._send_settings_form,
    "/api/config/audio-devices": DashboardRequestHandler._send_audio_devices,
    "/api/stream": DashboardRequestHandler._send_state_stream,
    "/api/terminal/console": DashboardRequestHandler._read_console,
    "/api/terminal/stream": DashboardRequestHandler._serve_stream,
    "/api/terminal/notices": DashboardRequestHandler._send_notices,
    "/api/terminal/slots": DashboardRequestHandler._send_slots,
    "/api/terminal/history": DashboardRequestHandler._send_history,
    "/camera/latest.jpg": DashboardRequestHandler._send_camera_snapshot,
}
GET_PREFIX_ROUTES: tuple[tuple[str, Route], ...] = (
    ("/static/", DashboardRequestHandler._send_static_file),
    (TERMINAL_PROGRESS_AUDIO_PREFIX, DashboardRequestHandler._send_progress_audio),
    ("/uploads/", DashboardRequestHandler._send_upload),
)
POST_ROUTES: dict[str, Route] = {
    "/api/terminal/console": DashboardRequestHandler._operate_console,
    **_paths(("/api/config/test-microphone", "/api/config/test-speaker"), DashboardRequestHandler._test_audio_device),
    "/api/uploads": DashboardRequestHandler._receive_upload,
    **_paths(("/api/terminal/slots/next", "/api/terminal/slots/previous"), DashboardRequestHandler._switch_slot),
    "/api/terminal/slots/select": DashboardRequestHandler._select_slot,
    "/api/terminal/turn": DashboardRequestHandler._receive_terminal_turn,
    "/api/events": DashboardRequestHandler._receive_event,
    "/api/control": DashboardRequestHandler._receive_control,
}
PUT_ROUTES: dict[str, Route] = {"/api/config": DashboardRequestHandler._save_settings_form}


def bind_handler(context: DashboardContext) -> type[DashboardRequestHandler]:
    """表示状態・設定・ARGOS 本体の口を入れた受け口のクラスを作る。"""
    return type("BoundDashboardRequestHandler", (DashboardRequestHandler,), {"context": context})
