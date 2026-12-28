"""端末で「アルゴス」と呼ばれて始まった発話を、母艦の呼びかけと同じに確かめる。"""

from __future__ import annotations

import logging
from typing import Protocol

from argos.config.settings import Settings
from argos.services.wakeword.addressing import AddressingDecision
from argos.services.wakeword.verification import (
    RejectedUtterance,
    check_wakeword_utterance,
)

log = logging.getLogger(__name__)


class AddressingJudge(Protocol):
    """発話が ARGOS への話しかけかを判定する口。"""

    def judge(self, transcript: str) -> AddressingDecision:
        """判定の結果を返す。"""


def is_addressed_by(judge: AddressingJudge | None, transcript: str) -> bool:
    """発話がARGOSへの話しかけかを判定する。判定できなかったときは受け付ける。

    判定のLLMが止まっていても、呼びかけには応答できるようにするため。
    """
    if judge is None:
        return True
    decision = judge.judge(transcript)
    log.info(
        "話しかけの判定: addressed=%s reason=%s elapsed=%.0fms",
        decision.is_addressed,
        decision.reason,
        decision.elapsed_ms,
    )
    return decision.is_addressed is not False


class CallAcceptance:
    """端末の呼びかけの発話を、会話へ渡してよいかを決める。

    端末のウェイクワードも、テレビや家族の会話に誤って反応する。母艦と同じ確かめを通さないと、
    呼びかけでない声がそのまま依頼として届くため。
    """

    def __init__(self, settings: Settings, judge: AddressingJudge | None) -> None:
        """設定と、話しかけの判定器を受け取る。"""
        self._settings = settings
        self._judge = judge

    def accepted_text(self, transcript: str) -> str | None:
        """会話へ渡す本文（先頭の呼びかけを除いたもの）を返す。呼びかけでない・話しかけでないなら None。"""
        verify_mode = self._settings.wakeword.verify
        checked = check_wakeword_utterance(transcript, self._settings.wakeword.aliases, verify_mode)
        if isinstance(checked, RejectedUtterance):
            # 文字起こしの本文は家族や仕事の会話を含むため、ログに出さない
            log.info("端末の呼びかけの発話を破棄します: reason=%s", checked.reason)
            return None
        if verify_mode == "intent" and not is_addressed_by(self._judge, checked.transcript):
            log.info("ARGOSへの話しかけではないため、端末の呼びかけの発話を破棄します")
            return None
        return checked.text
