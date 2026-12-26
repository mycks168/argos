"""HDMI ダッシュボードの HTTP サーバー（画面・API・SSE）の起動と停止。"""

from __future__ import annotations

import logging
import ssl
import threading
from dataclasses import replace
from http.server import ThreadingHTTPServer

from argos.services.dashboard.request_base import DashboardContext
from argos.services.dashboard.request_handler import bind_handler
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.tls import ensure_self_signed_certificate

log = logging.getLogger(__name__)

# 止めるときに、受け付けのスレッドの終わりを待つ長さ
STOP_JOIN_TIMEOUT_SECONDS = 2


class DashboardServer:
    """ダッシュボード画面、API、SSEを別スレッドで提供する。"""

    def __init__(
        self,
        state: DashboardState,
        config: DashboardServerConfig,
        handlers: DashboardHandlers | None = None,
    ) -> None:
        """表示状態・サーバーの設定・ARGOS 本体の口を持つ。"""
        self._context = DashboardContext(
            state=state,
            config=replace(config, view=config.view.normalized(), tls=config.tls.expanded()),
            handlers=handlers or DashboardHandlers(),
        )
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        """起動済みサーバーのアドレスを返す。"""
        if self._server is None:
            return self._context.config.host, self._context.config.port
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        """HTTPサーバーをバックグラウンドで起動する。"""
        config = self._context.config
        tls_context = self._tls_context()
        self._server = ThreadingHTTPServer((config.host, config.port), bind_handler(self._context))
        if tls_context is not None:
            self._server.socket = tls_context.wrap_socket(self._server.socket, server_side=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        scheme = "https" if config.tls.is_enabled else "http"
        log.info("HDMIダッシュボード起動: %s://%s:%d", scheme, *self.address)

    def _tls_context(self) -> ssl.SSLContext | None:
        """HTTPS なら、証明書を用意して TLS の設定を返す。ポートを開く前に作り、失敗したら起動しない。"""
        config = self._context.config
        if not config.tls.is_enabled:
            return None
        ensure_self_signed_certificate(config.tls.certificate_path, config.tls.key_path, config.host)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(config.tls.certificate_path, config.tls.key_path)
        return context

    def stop(self) -> None:
        """HTTPサーバーを停止する。端末表示の接続も閉じる。"""
        terminal = self._context.handlers.terminal
        if terminal is not None:
            terminal.close_console()
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=STOP_JOIN_TIMEOUT_SECONDS)
        self._server = None
        self._thread = None
