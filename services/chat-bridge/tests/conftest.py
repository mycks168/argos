"""テストで共通に使う設定ファイルと、偽の接続部品。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from aiohttp import web

from chat_bridge.port import ChatError, ChatListener, IncomingPost, SendTarget

CONFIG_TEXT = """
bots:
  - {name: home, type: discord, token_env: HOME_BOT_TOKEN}
destinations:
  - {name: 家族, bot: home, channel_id: "100"}
members:
  - {name: 花子, aliases: [お母さん], accounts: [{type: discord, user_id: "200"}], message_bot: home}
"""
# 家のボット（番号 1）が家族のチャンネル（100）を読み、花子（200）の相談に答える設定。
RECEIVING_CONFIG_TEXT = """
bots:
  - name: home
    type: discord
    token_env: HOME_BOT_TOKEN
    slot: {name: 家, provider: antigravity}
    allowed_members: [花子]
destinations:
  - {name: 家族, bot: home, channel_id: "100", is_read_aloud: true}
members:
  - {name: 花子, accounts: [{type: discord, user_id: "200"}], message_bot: home}
peer_bots:
  - {name: 個人用, type: discord, user_id: "2"}
"""
SECRETS_TEXT = "CHAT_BRIDGE_API_TOKEN=api-token\nHOME_BOT_TOKEN=bot-token\n"


class FakeConnector:
    """投稿を残すだけの接続部品。failure を入れると、投稿で失敗する。"""

    def __init__(self) -> None:
        """何も投稿していない状態で始める。"""
        self.sent: list[tuple[SendTarget, str]] = []
        self.failure: Exception | None = None
        self.is_open = False
        self.user_id = "1"
        self.replies: list[tuple[str, str]] = []
        self.marked: list[str] = []
        self.typing_post_ids: list[str] = []
        self.history: list[IncomingPost] = []
        self.history_failures: list[ChatError] = []
        self.listener: ChatListener | None = None
        self.receive_failure: Exception | None = None

    async def open(self) -> None:
        """ログインしたことにする。"""
        self.is_open = True

    async def close(self) -> None:
        """閉じたことにする。"""
        self.is_open = False

    async def send(self, target: SendTarget, text: str) -> str:
        """投稿を残し、番号を返す。"""
        if self.failure is not None:
            raise self.failure
        self.sent.append((target, text))
        return "300"

    async def receive(self, listener: ChatListener) -> None:
        """受け取る側を覚え、つながったことにして待ち続ける。"""
        self.listener = listener
        if self.receive_failure is not None:
            raise self.receive_failure
        listener.on_connected()
        await asyncio.Event().wait()

    async def reply(self, post: IncomingPost, text: str) -> None:
        """返信を残す。"""
        if self.failure is not None:
            raise self.failure
        self.replies.append((post.post_id, text))

    async def mark_undelivered(self, post: IncomingPost) -> None:
        """印を付けた投稿を残す。"""
        if self.failure is not None:
            raise self.failure
        self.marked.append(post.post_id)

    @asynccontextmanager
    async def typing(self, post: IncomingPost) -> AsyncIterator[None]:
        """入力中を出した投稿を残す。"""
        self.typing_post_ids.append(post.post_id)
        yield

    async def latest_post_id(self, channel_id: str) -> str:
        """用意した投稿の最後の番号を返す。"""
        return self.history[-1].post_id if self.history else "0"

    async def posts_after(self, channel_id: str, post_id: str) -> list[IncomingPost]:
        """用意した投稿のうち、後のものを返す。history_failures があれば、その回数だけ失敗する。"""
        if self.history_failures:
            raise self.history_failures.pop()
        return [post for post in self.history if int(post.post_id) > int(post_id)]


@dataclass
class FakeArgos:
    """届いた要求を残し、決めた答えを返す偽の本体。answers は、相談のたびに先頭から使う SSE の本文。"""

    notices: list[dict[str, object]] = field(default_factory=list)
    questions: list[tuple[dict[str, str], str]] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    status: int = 200

    def app(self) -> web.Application:
        """本体の窓口をまねる。"""

        async def events(request: web.Request) -> web.Response:
            """知らせを残す。"""
            assert request.headers["Authorization"] == "Bearer argos-token"
            if self.status == 200:
                self.notices.append(await request.json())
            return web.json_response({}, status=self.status)

        async def turn(request: web.Request) -> web.Response:
            """相談を残し、用意した答えを返す。"""
            headers = {"turn_id": request.headers["X-Argos-Turn-Id"], "accept": request.headers["Accept"]}
            self.questions.append(({**request.query, **headers}, await request.text()))
            return web.Response(text=self.answers.pop(0), content_type="text/event-stream", status=self.status)

        app = web.Application()
        app.router.add_post("/api/events", events)
        app.router.add_post("/api/terminal/turn", turn)
        return app


def sse(event: str, **data: object) -> str:
    """本体が返す SSE のイベント1つ分の文字列を作る。"""
    return f"event: {event}\ndata: {json.dumps({'event': event, **data}, ensure_ascii=False)}\n\n"


def post_of(text: str = "迎えに来て", post_id: str = "500", age: timedelta = timedelta()) -> IncomingPost:
    """家族のチャンネルに花子が書いた投稿を作る。ほかの項目は dataclasses.replace で変える。"""
    return IncomingPost(post_id, "100", "200", "はなちゃん", text, datetime.now(UTC) - age)


async def until(condition: Callable[[], object]) -> None:
    """条件を満たすまで待つ。満たさなければ、時間切れで失敗する。"""
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


def write_private(path: Path, text: str) -> Path:
    """本人だけが読めるファイルを書く。"""
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.fixture
def config_directory(tmp_path: Path) -> Path:
    """正しい設定とトークンが入ったフォルダ。"""
    write_private(tmp_path / "config.yaml", CONFIG_TEXT)
    write_private(tmp_path / "secrets.env", SECRETS_TEXT)
    return tmp_path


@pytest.fixture
def connector() -> FakeConnector:
    """偽の接続部品。"""
    return FakeConnector()
