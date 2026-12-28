"""端末の呼びかけの発話を、母艦と同じに確かめることのテスト。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_app import _settings

from argos.config.wakeword_verify import WakewordVerifyMode
from argos.core.call_acceptance import CallAcceptance
from argos.services.wakeword.addressing import AddressingDecision


class Judge:
    """決まった判定を返す、話しかけの判定器。"""

    def __init__(self, is_addressed: bool | None) -> None:
        """返す判定を受け取る。"""
        self.is_addressed = is_addressed
        self.asked: list[str] = []

    def judge(self, transcript: str) -> AddressingDecision:
        """受け取った文を覚えて、決まった判定を返す。"""
        self.asked.append(transcript)
        return AddressingDecision(self.is_addressed, 1.0)


def _acceptance(mode: WakewordVerifyMode, judge: Judge | None = None) -> CallAcceptance:
    """確かめ方と判定器を決めて作る。"""
    return CallAcceptance(replace(_settings(), wakeword_verify=mode), judge)


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [("アルゴス、天気は", "天気は"), ("天気は", None), ("アルゴス", None)],
)
def test_call_needs_the_wake_word_and_a_request(transcript: str, expected: str | None) -> None:
    """呼びかけが無い発話と、呼びかけだけの発話は渡さない。渡すときは呼びかけを除く。"""
    assert _acceptance("wakeword").accepted_text(transcript) == expected


@pytest.mark.parametrize(("is_addressed", "expected"), [(False, None), (True, "天気は"), (None, "天気は")])
def test_intent_mode_asks_whether_argos_is_addressed(is_addressed: bool | None, expected: str | None) -> None:
    """話しかけでないと判定したら渡さない。判定できなければ渡す。"""
    judge = Judge(is_addressed)
    assert _acceptance("intent", judge).accepted_text("アルゴス、天気は") == expected
    assert judge.asked == ["アルゴス、天気は"]


def test_intent_mode_without_a_judge_accepts() -> None:
    """判定器が無ければ、呼びかけがあれば渡す。"""
    assert _acceptance("intent").accepted_text("アルゴス、天気は") == "天気は"


def test_off_mode_passes_the_text() -> None:
    """確かめない設定なら、呼びかけが無くても渡す。"""
    assert _acceptance("off").accepted_text("天気は") == "天気は"
