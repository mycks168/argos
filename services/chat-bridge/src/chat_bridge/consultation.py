"""ボットへの相談を、順番に本体のスロットへ渡して返信する。"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass

from chat_bridge.argos_client import ArgosBusyError, ArgosClient, ArgosError, ArgosLockedError
from chat_bridge.config import Bot, BridgeConfig, Slot
from chat_bridge.phrasing import consultation_text, reply_chunks
from chat_bridge.port import ChatConnector, ChatError, IncomingPost
from chat_bridge.state_files import AuditLog, AuditRecord, AuditResult

log = logging.getLogger(__name__)

MAX_WAITING_PER_MEMBER = 5
# 同じスロットを ARGOS の前の人が使っていることがあるので、空くのを少し待つ。
BUSY_RETRY_DELAYS_SECONDS = (10.0, 20.0, 30.0, 60.0)

NOT_ALLOWED_REPLY = "登録した人にだけ答えるよ"
CROWDED_REPLY = "順番待ちがいっぱいだよ。前の答えを待ってね"
EMPTY_REPLY = "用件も書いてね"
LOCKED_REPLY = "今は答えられないよ"
BUSY_REPLY = "ほかの話に答えているところだよ。少しあとで、もう一度頼んでね"
FAILED_REPLY = "うまく答えを受け取れなかったよ。頼んだことが進んでいるかもしれないから、確かめてね"


@dataclass(frozen=True)
class AnsweringBot:
    """相談に答えるボット。members は、頼める人のアカウントの番号と呼び名。"""

    name: str
    slot: Slot
    members: dict[str, str]
    connector: ChatConnector

    @classmethod
    def from_config(cls, config: BridgeConfig, bot: Bot, slot: Slot, connector: ChatConnector) -> AnsweringBot:
        """allowed_members の人の、このチャットのアカウントを集める。"""
        members = {
            account.user_id: member.name
            for member in config.members
            if member.name in bot.allowed_members
            for account in member.accounts
            if account.type == bot.type
        }
        return cls(bot.name, slot, members, connector)


class ConsultationDesk:
    """1つのボットへの相談を受け付け、1件ずつ答える。"""

    def __init__(self, bot: AnsweringBot, argos: ArgosClient, audit: AuditLog) -> None:
        """ボットと、本体の窓口、記録の残し先を受け取る。"""
        self._bot = bot
        self._argos = argos
        self._audit = audit
        self._waiting: asyncio.Queue[IncomingPost] = asyncio.Queue()
        self._waiting_counts: Counter[str] = Counter()

    async def accept(self, post: IncomingPost) -> None:
        """頼める人の相談なら順番に並べる。受けられなければ、理由を返信する。"""
        refusal = self._refusal(post)
        if refusal:
            self._record(post, "refused")
            await self._reply(post, refusal)
            return
        self._record(post, "accepted")
        self._waiting_counts[post.author_id] += 1
        self._waiting.put_nowait(post)

    def _refusal(self, post: IncomingPost) -> str:
        """受けられない理由を返す。受けられるなら空文字。"""
        if post.author_id not in self._bot.members:
            return NOT_ALLOWED_REPLY
        if not post.text.strip():
            return EMPTY_REPLY
        return CROWDED_REPLY if self._waiting_counts[post.author_id] >= MAX_WAITING_PER_MEMBER else ""

    async def run(self) -> None:
        """並んだ相談に、1件ずつ答え続ける。"""
        while True:
            post = await self._waiting.get()
            try:
                await self._answer(post)
            except Exception:
                # 1件の失敗で、ほかの人の相談まで止めない。
                log.exception("相談の処理に失敗しました: ボット=%s 投稿=%s", self._bot.name, post.post_id)
                self._record(post, "failed")
            finally:
                self._waiting_counts[post.author_id] -= 1

    async def _answer(self, post: IncomingPost) -> None:
        """本体に相談し、答えを返信する。"""
        async with self._bot.connector.typing(post):
            answer, is_answered = await self._ask(post)
        is_replied = await self._reply(post, answer)
        self._record(post, "succeeded" if is_answered and is_replied else "failed")

    async def _ask(self, post: IncomingPost) -> tuple[str, bool]:
        """本体の答えと True を返す。答えをもらえなければ、代わりの返信と False。"""
        text = consultation_text(self._bot.members[post.author_id], post)
        for attempt, delay_seconds in enumerate((*BUSY_RETRY_DELAYS_SECONDS, None)):
            # 断られた相談の番号は本体が受け取り済みにしているので、試すたびに変える。
            turn_id = f"chat-{self._bot.connector.user_id}-{post.post_id}-{attempt}"
            try:
                answer = await self._argos.ask(self._bot.slot, text, turn_id)
                return (answer, True) if answer.strip() else (FAILED_REPLY, False)
            except ArgosBusyError:
                if delay_seconds is not None:
                    await asyncio.sleep(delay_seconds)
            except ArgosLockedError:
                return LOCKED_REPLY, False
            except ArgosError as failure:
                # 本体では進んでいるかもしれず、頼み直すと二重に動くので、送り直さない。
                log.warning("相談に答えられませんでした: ボット=%s: %s", self._bot.name, failure)
                return FAILED_REPLY, False
        return BUSY_REPLY, False

    async def _reply(self, post: IncomingPost, text: str) -> bool:
        """返信する。できたかを返す。"""
        try:
            for chunk in reply_chunks(text):
                await self._bot.connector.reply(post, chunk)
        except ChatError as failure:
            log.warning("返信できませんでした: ボット=%s 投稿=%s: %s", self._bot.name, post.post_id, failure)
            return False
        return True

    def _record(self, post: IncomingPost, result: AuditResult) -> None:
        """相談を記録に残す。"""
        member = self._bot.members.get(post.author_id, "")
        self._audit.write(
            AuditRecord(self._bot.name, member, post.author_id, post.channel_id, post.post_id, post.text, result)
        )
