"""android-control スキルのテスト設定。scripts を import できるようにし、アプリの受け口の代わりを立てる。"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

TOKEN = "test-control-token"
# 終了の待ちを短くするため、待ち受けの見回りを細かくする。
POLL_INTERVAL_SECONDS = 0.01


@dataclass
class FakeApp:
    """受けた指示を記録し、決めておいた応答を返す。"""

    url: str = ""
    status: int = 200
    reply: object = field(default_factory=lambda: {"ok": True, "reason": ""})
    # 指示の種類ごとの応答。無い種類には reply を返す。
    replies: dict[str, object] = field(default_factory=dict)
    raw_reply: bytes | None = None
    received: list[dict] = field(default_factory=list)
    authorizations: list[str] = field(default_factory=list)


class QuietHandler(WSGIRequestHandler):
    """テストの出力を汚さないよう、アクセスログを出さない。"""

    def log_message(self, *_args: object) -> None:
        """何もしない。"""


@pytest.fixture
def fake_app() -> Iterator[FakeApp]:
    """アプリの受け口（IF-06）の代わり。"""
    app = FakeApp()

    def answer(environ: dict, start_response: Callable[[str, list[tuple[str, str]]], object]) -> list[bytes]:
        """本文と認証ヘッダーを記録し、決めておいた応答を返す。"""
        length = int(environ.get("CONTENT_LENGTH") or "0")
        command = json.loads(environ["wsgi.input"].read(length))
        app.received.append(command)
        app.authorizations.append(environ.get("HTTP_AUTHORIZATION", ""))
        reply = app.replies.get(command.get("command"), app.reply)
        body = app.raw_reply if app.raw_reply is not None else json.dumps(reply).encode()
        start_response(f"{app.status} STATUS", [("Content-Length", str(len(body)))])
        return [body]

    server = make_server("127.0.0.1", 0, answer, handler_class=QuietHandler)
    thread = threading.Thread(target=server.serve_forever, args=(POLL_INTERVAL_SECONDS,), daemon=True)
    thread.start()
    app.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield app
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def environ(tmp_path: Path, fake_app: FakeApp) -> dict[str, str]:
    """受け口の URL・トークンのファイル・状態ファイルを一時フォルダに向ける。"""
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    return {
        "ARGOS_ANDROID_URL": fake_app.url + "/",
        "ARGOS_ANDROID_TOKEN_FILE": str(token_file),
        "ARGOS_ANDROID_STATE_PATH": str(tmp_path / "state" / "trip.json"),
    }
