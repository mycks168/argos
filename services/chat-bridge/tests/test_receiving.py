"""偽のチャットと偽の本体をつなぎ、投稿が届いてから、読み上げか返信までを通すテスト。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestServer
from conftest import RECEIVING_CONFIG_TEXT, FakeArgos, FakeConnector, post_of, sse, until, write_private

from chat_bridge import announcer, connection_watch, consultation, inbox, phrasing
from chat_bridge.argos_client import ArgosClient
from chat_bridge.config import load_config
from chat_bridge.port import ChatDisconnectedError, ChatListener, IncomingPost
from chat_bridge.receiving import ReceivingParts, receiving_jobs

MENTION = replace(post_of("明日の天気は？"), mentioned_ids=frozenset({"1"}))
OLD = timedelta(hours=1)


@dataclass
class Bridge:
    """動いているブリッジと、その両側の偽物。"""

    chat: FakeConnector
    argos: FakeArgos
    state: Path

    @property
    def listener(self) -> ChatListener:
        """接続部品に渡された受け口。"""
        assert self.chat.listener is not None
        return self.chat.listener

    def post(self, *posts: IncomingPost) -> None:
        """投稿が届いたことにする。"""
        for post in posts:
            self.listener.on_post(post)

    def cursor(self) -> str | None:
        """保存された、家族のチャンネルの位置を返す。"""
        path = self.state / "cursor.json"
        return json.loads(path.read_text(encoding="utf-8")).get("100") if path.exists() else None

    def results(self) -> list[str]:
        """相談の記録の結果を、書いた順に返す。"""
        lines = [line for path in self.state.glob("audit-*") for line in path.read_text(encoding="utf-8").splitlines()]
        return [json.loads(line)["result"] for line in lines]


Scenario = Callable[[Bridge], Awaitable[None]]
Play = Callable[..., Bridge]


@pytest.fixture
def play(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Play:
    """ブリッジを動かして筋書きを進める関数。待ち時間は縮めておく。"""
    monkeypatch.setattr(announcer, "RETRY_DELAYS_SECONDS", (0.0,))
    monkeypatch.setattr(inbox, "CATCH_UP_RETRY_DELAYS_SECONDS", (0.0,))
    monkeypatch.setattr(consultation, "BUSY_RETRY_DELAYS_SECONDS", (0.0,))
    monkeypatch.setattr(connection_watch, "ALERT_AFTER_SECONDS", 0.05)

    def run(scenario: Scenario, *, config_text: str = RECEIVING_CONFIG_TEXT, chat: FakeConnector | None = None) -> Bridge:
        """設定を書いて動かし、筋書きが終わったら止める。"""
        config = load_config(write_private(tmp_path / "config.yaml", config_text))
        bridge = Bridge(chat or FakeConnector(), FakeArgos(), tmp_path / "state")

        async def main() -> None:
            """本体を立て、受信の仕事を動かす。"""
            async with TestServer(bridge.argos.app()) as server, aiohttp.ClientSession() as session:
                argos = ArgosClient(session, str(server.make_url("/")), "argos-token")
                connectors = {bot.name: bridge.chat for bot in config.bots}
                jobs = receiving_jobs(ReceivingParts(config, connectors, argos, bridge.state))
                running = [asyncio.create_task(job) for job in jobs]
                await until(lambda: bridge.chat.listener is not None)
                await scenario(bridge)
                for task in running:
                    task.cancel()
                await asyncio.gather(*running, return_exceptions=True)

        asyncio.run(main())
        return bridge

    return run


def test_family_post_is_read_aloud(play: Play) -> None:
    """家族のチャンネルの投稿を、設定の呼び名を付けて読み上げ、位置を進める。"""

    async def scenario(bridge: Bridge) -> None:
        """登録した人と、登録していない人が書く。"""
        bridge.post(post_of(), replace(post_of("やあ", "501"), author_id="999", author_name="おじさん"))
        await until(lambda: bridge.cursor() == "501")

    bridge = play(scenario)
    common = {"type": "notification", "source": "chat-bridge", "sound": True, "speak": True}
    assert bridge.argos.notices == [
        {**common, "title": "花子から", "text": "迎えに来て"},
        {**common, "title": "おじさんから", "text": "やあ"},
    ]


@pytest.mark.parametrize(("quiet", "age"), [("", OLD), ('quiet_hours: [{start: "00:00", end: "23:59:59.999999"}]', timedelta())])
def test_old_or_quiet_post_is_shown_only(play: Play, quiet: str, age: timedelta) -> None:
    """古い投稿と、静かにする時間帯の投稿は、画面だけに出す。"""

    async def scenario(bridge: Bridge) -> None:
        """1件書く。"""
        bridge.post(post_of(age=age))
        await until(lambda: bridge.argos.notices)

    notice = play(scenario, config_text=RECEIVING_CONFIG_TEXT + quiet).argos.notices[0]
    assert (notice["speak"], notice["sound"], notice["text"]) == (False, False, "迎えに来て")


def test_post_without_content_is_skipped(play: Play) -> None:
    """読むものがない投稿は、知らせずに進む。"""

    async def scenario(bridge: Bridge) -> None:
        """空の投稿を書く。"""
        bridge.post(post_of(""))
        await until(lambda: bridge.cursor() == "500")

    assert play(scenario).argos.notices == []


@pytest.mark.parametrize("can_mark", [True, False])
def test_undelivered_post_is_marked(play: Play, can_mark: bool, caplog: pytest.LogCaptureFixture) -> None:
    """本体に渡せなければ印を付ける。印も付けられなくても、次へ進む。"""

    async def scenario(bridge: Bridge) -> None:
        """本体が失敗を返す間に書く。"""
        bridge.argos.status = 500
        bridge.chat.failure = None if can_mark else ChatDisconnectedError("切断")
        bridge.post(post_of())
        await until(lambda: bridge.cursor() == "500")

    assert play(scenario).chat.marked == (["500"] if can_mark else [])
    assert ("印を付けられませんでした" in caplog.text) is not can_mark


def test_missed_posts_are_caught_up_once(play: Play) -> None:
    """初回は過去を読まず、つなぎ直したら、切れていた間の投稿だけを1回ずつ読む。取り出しに失敗したら試し直す。"""
    chat = FakeConnector()
    chat.history = [post_of("前からある", "400")]

    async def scenario(bridge: Bridge) -> None:
        """切れている間に1件増え、同じ投稿があとからも届く。"""
        await until(lambda: bridge.cursor() == "400")
        missed = post_of("切れていた間", "401")
        chat.history.append(missed)
        chat.history_failures.append(ChatDisconnectedError("切断"))
        bridge.listener.on_connected()
        bridge.post(missed, post_of("そのあと", "402"))
        await until(lambda: bridge.cursor() == "402")

    assert [notice["text"] for notice in play(scenario, chat=chat).argos.notices] == ["切れていた間", "そのあと"]


def test_gives_up_catching_up_but_keeps_receiving(play: Play) -> None:
    """続きを取り出せないままでも、届いた投稿は扱う。"""
    chat = FakeConnector()

    async def scenario(bridge: Bridge) -> None:
        """取り出しが失敗し続ける。"""
        await until(lambda: bridge.cursor() == "0")
        chat.history_failures = [ChatDisconnectedError("切断"), ChatDisconnectedError("切断")]
        bridge.listener.on_connected()
        bridge.post(post_of())
        await until(lambda: bridge.cursor() == "500")

    assert len(play(scenario, chat=chat).argos.notices) == 1


def test_broken_post_does_not_stop_others(play: Play, monkeypatch: pytest.MonkeyPatch) -> None:
    """1件の処理が思わぬ形で失敗しても、次の投稿を読む。"""
    original = phrasing.spoken_text

    def fragile(post: IncomingPost) -> str:
        """500 番だけ失敗する。"""
        if post.post_id == "500":
            raise RuntimeError("想定外")
        return original(post)

    monkeypatch.setattr(announcer, "spoken_text", fragile)

    async def scenario(bridge: Bridge) -> None:
        """続けて2件書く。"""
        bridge.post(post_of(), post_of("次", "501"))
        await until(lambda: bridge.cursor() == "501")

    assert [notice["text"] for notice in play(scenario).argos.notices] == ["次"]


def test_mention_is_answered_quietly(play: Play) -> None:
    """メンションには、入力中を出してから返信し、声には出さず、記録を残す。"""

    async def scenario(bridge: Bridge) -> None:
        """相談する。"""
        bridge.argos.answers = [sse("done", text="晴れだよ")]
        bridge.post(MENTION)
        await until(lambda: len(bridge.results()) == 2)

    bridge = play(scenario)
    assert bridge.chat.replies == [("500", "晴れだよ")]
    assert bridge.chat.typing_post_ids == ["500"]
    assert bridge.argos.notices == []
    assert bridge.results() == ["accepted", "succeeded"]
    query, text = bridge.argos.questions[0]
    assert (query["name"], query["turn_id"]) == ("家", "chat-1-500-0")
    assert text == "（チャットでの花子からの相談）\n明日の天気は？"


@pytest.mark.parametrize(
    ("post", "reply"),
    [(replace(MENTION, author_id="999"), consultation.NOT_ALLOWED_REPLY), (replace(MENTION, text=""), consultation.EMPTY_REPLY)],
)
def test_refused_mention_never_reaches_argos(play: Play, post: IncomingPost, reply: str) -> None:
    """登録していない人の相談と、中身のない相談は、本体へ渡さずに断る。"""

    async def scenario(bridge: Bridge) -> None:
        """断られる相談をする。"""
        bridge.post(post)
        await until(lambda: bridge.chat.replies)

    bridge = play(scenario)
    assert bridge.chat.replies == [("500", reply)]
    assert (bridge.argos.questions, bridge.results()) == ([], ["refused"])


@pytest.mark.parametrize(
    ("answers", "reply", "result"),
    [
        ([sse("error", code="busy"), sse("done", text="できた")], "できた", "succeeded"),
        ([sse("error", code="busy")] * 2, consultation.BUSY_REPLY, "failed"),
        ([sse("error", code="locked")], consultation.LOCKED_REPLY, "failed"),
        ([sse("error", message="失敗")], consultation.FAILED_REPLY, "failed"),
        ([sse("done", text=" ")], consultation.FAILED_REPLY, "failed"),
    ],
)
def test_unanswered_mention_is_explained(play: Play, answers: list[str], reply: str, result: str) -> None:
    """処理中なら試し直し、答えをもらえなければ、理由に合う返信をする。"""

    async def scenario(bridge: Bridge) -> None:
        """本体が決めた順に答える。"""
        bridge.argos.answers = list(answers)
        bridge.post(MENTION)
        await until(lambda: len(bridge.results()) == 2)

    bridge = play(scenario)
    assert bridge.chat.replies == [("500", reply)]
    assert bridge.results()[-1] == result
    assert len({query["turn_id"] for query, _text in bridge.argos.questions}) == len(answers)


def test_failed_reply_is_recorded(play: Play) -> None:
    """答えをもらっても、返信できなければ失敗と記録する。"""

    async def scenario(bridge: Bridge) -> None:
        """チャットが切れている。"""
        bridge.argos.answers = [sse("done", text="晴れだよ")]
        bridge.chat.failure = ChatDisconnectedError("切断")
        bridge.post(MENTION)
        await until(lambda: len(bridge.results()) == 2)

    assert play(scenario).results() == ["accepted", "failed"]


def test_unexpected_failure_does_not_stop_desk(play: Play) -> None:
    """1件が思わぬ形で失敗しても、次の相談に答える。"""

    async def scenario(bridge: Bridge) -> None:
        """1件目の途中で、接続部品が壊れる。"""
        bridge.chat.failure = RuntimeError("想定外")
        bridge.argos.answers = [sse("done", text="一"), sse("done", text="二")]
        bridge.post(MENTION)
        await until(lambda: len(bridge.results()) == 2)
        bridge.chat.failure = None
        bridge.post(replace(MENTION, post_id="501"))
        await until(lambda: bridge.chat.replies)

    assert play(scenario).chat.replies == [("501", "二")]


def test_too_many_waiting_mentions_are_refused(play: Play, monkeypatch: pytest.MonkeyPatch) -> None:
    """1人が並べられるのは5件まで。"""
    monkeypatch.setattr(consultation, "BUSY_RETRY_DELAYS_SECONDS", (60.0,))

    async def scenario(bridge: Bridge) -> None:
        """1件目を待たせたまま、続けて頼む。"""
        bridge.argos.answers = [sse("error", code="busy")]
        bridge.post(*(replace(MENTION, post_id=str(500 + index)) for index in range(6)))
        await until(lambda: bridge.chat.replies)

    assert play(scenario).chat.replies == [("505", consultation.CROWDED_REPLY)]


def test_old_mention_is_marked_instead_of_run(play: Play) -> None:
    """止まっていた間の古い頼みごとは、動かさずに印を付ける。"""

    async def scenario(bridge: Bridge) -> None:
        """1時間前の相談が届く。"""
        bridge.post(replace(post_of(age=OLD), mentioned_ids=frozenset({"1"})))
        await until(lambda: bridge.chat.marked)

    bridge = play(scenario)
    assert (bridge.argos.questions, bridge.chat.replies) == ([], [])


def test_bot_without_slot_does_not_answer(play: Play) -> None:
    """スロットのないボットは、読み上げだけをして相談には答えない。"""
    text = RECEIVING_CONFIG_TEXT.replace("    slot: {name: 家, provider: antigravity}\n    allowed_members: [花子]\n", "")

    async def scenario(bridge: Bridge) -> None:
        """相談のあとに、ふつうの投稿をする。"""
        bridge.post(MENTION, post_of(post_id="501"))
        await until(lambda: bridge.cursor() == "501")

    bridge = play(scenario, config_text=text)
    assert (len(bridge.argos.notices), bridge.chat.replies) == (1, [])


def test_long_disconnection_is_shown(play: Play, caplog: pytest.LogCaptureFixture) -> None:
    """切れたまま戻らなければ1回だけ画面に知らせ、すぐ戻れば知らせない。"""

    async def scenario(bridge: Bridge) -> None:
        """すぐ戻るとき、戻らないとき、知らせも届かないときを続ける。"""
        bridge.listener.on_disconnected()
        bridge.listener.on_connected()
        await asyncio.sleep(0.1)
        assert bridge.argos.notices == []
        bridge.listener.on_disconnected()
        bridge.listener.on_disconnected()
        await until(lambda: bridge.argos.notices)
        bridge.listener.on_connected()
        bridge.argos.status = 500
        bridge.listener.on_disconnected()
        await until(lambda: "接続が切れていることを" in caplog.text)

    notices = play(scenario).argos.notices
    assert [(notice["title"], notice["speak"]) for notice in notices] == [("チャットとの接続", False)]
