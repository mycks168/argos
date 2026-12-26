"""エージェントの応答を待つ間の進み具合の案内（開始の一言と、待っている間の一言）。"""

from __future__ import annotations

import logging
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.defaults import (
    DEFAULT_AGENT_PROGRESS_START_PHRASES,
    DEFAULT_AGENT_PROGRESS_WAIT_PHRASES,
)
from argos.services.acknowledgement.selector import AcknowledgementSelector

log = logging.getLogger(__name__)


def select_progress_start_phrase(
    user_text: str,
    acknowledgement: AcknowledgementSelector | None,
    phrases: tuple[str, ...],
) -> str:
    """発話内容を考慮して処理開始時の短い案内文を選ぶ。"""
    candidates = phrases or DEFAULT_AGENT_PROGRESS_START_PHRASES
    if acknowledgement is not None and user_text:
        return acknowledgement.select_phrase(user_text, candidates)
    return random.choice(candidates)


def select_progress_wait_phrase(phrases: tuple[str, ...]) -> str:
    """長時間処理中に使う短い案内文を候補から選ぶ。"""
    return random.choice(phrases or DEFAULT_AGENT_PROGRESS_WAIT_PHRASES)


@dataclass(frozen=True)
class ProgressTiming:
    """最初の待機の一言までの秒数と、そのあとの間隔。"""

    first_delay_seconds: float
    interval_seconds: float


@dataclass(frozen=True)
class ProgressPhrases:
    """開始の一言と待機の一言の候補。空なら既定の候補を使う。"""

    start: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_START_PHRASES
    wait: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_WAIT_PHRASES


@dataclass(frozen=True)
class ProgressOpening:
    """開始の一言の選び方。

    first_reply を渡すと、その戻り値（stt-gateway が作った最初の返事）を使う。None や空文字なら、
    user_text の語尾に合う候補を acknowledgement で選ぶ（なければ候補からでたらめに選ぶ）。
    """

    user_text: str = ""
    acknowledgement: AcknowledgementSelector | None = None
    first_reply: Callable[[], str | None] | None = None


class AgentProgressAnnouncer:
    """LLMエージェント待機中の進捗音声を管理する。"""

    def __init__(
        self,
        speak_status: Callable[[str], None],
        timing: ProgressTiming,
        phrases: ProgressPhrases = ProgressPhrases(),
        opening: ProgressOpening = ProgressOpening(),
    ) -> None:
        """読み上げ関数と通知間隔、進捗フレーズ、開始の一言の選び方を持つ。"""
        self._speak_status = speak_status
        self._first_delay_seconds = timing.first_delay_seconds
        self._interval_seconds = timing.interval_seconds
        self._user_text = opening.user_text
        self._acknowledgement = opening.acknowledgement
        self._start_phrases = phrases.start or DEFAULT_AGENT_PROGRESS_START_PHRASES
        self._wait_phrases = phrases.wait or DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
        self._first_reply = opening.first_reply
        # 開始メッセージに最初の返事を使ったか。使ったときは、エージェントへ補足を付ける。
        self.used_first_reply = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """開始メッセージを読み上げ、待機通知スレッドを起動する。"""
        phrase = self._take_first_reply()
        self.used_first_reply = bool(phrase)
        if not phrase:
            phrase = select_progress_start_phrase(
                self._user_text,
                self._acknowledgement,
                self._start_phrases,
            )
        self._speak_status(phrase)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _take_first_reply(self) -> str:
        """最初の返事を取り出す。取り出せなければ空文字を返す。"""
        if self._first_reply is None:
            return ""
        try:
            return (self._first_reply() or "").strip()
        except Exception:
            log.exception("最初の返事を取得できませんでした")
            return ""

    def stop(self) -> None:
        """待機通知を停止する。"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _run(self) -> None:
        """一定時間ごとに待機中メッセージを読み上げる。"""
        if self._stop.wait(self._first_delay_seconds):
            return
        while not self._stop.is_set():
            self._speak_random(self._wait_phrases)
            if self._stop.wait(self._interval_seconds):
                return

    def _speak_random(self, phrases: tuple[str, ...]) -> None:
        """候補からランダムに1つ読み上げる。"""
        self._speak_status(select_progress_wait_phrase(phrases))
