"""端末と母艦が同じ呼びかけに反応したとき、母艦を優先することのテスト。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from unittest.mock import Mock

import pytest

from argos.core.called_turn import CalledTurn
from argos.core.mothership_calls import MAX_RECORDING_SECONDS, MothershipCalls
from argos.core.terminal_stream_turn import TerminalStreamPorts, TerminalStreamTurn


class Clock:
    """手で進める時計。"""

    def __init__(self) -> None:
        """100 秒から始める。"""
        self.now = 100.0

    def __call__(self) -> float:
        """今の時刻を返す。"""
        return self.now


@pytest.fixture
def clock() -> Clock:
    """手で進める時計を返す。"""
    return Clock()


@pytest.fixture
def calls(clock: Clock) -> MothershipCalls:
    """手で進める時計を使う記録を返す。"""
    return MothershipCalls(clock)


def test_no_call_on_the_mothership_is_not_superseded(calls):
    """母艦が何も聞いていなければ、待たずに端末が答える。"""
    assert calls.overlaps(calls.now()) is False
    assert calls.supersedes(calls.now()) is False


@pytest.mark.parametrize("is_mothership_first", [True, False])
@pytest.mark.parametrize("is_heard", [True, False])
def test_overlapping_call_follows_the_verdict(calls, clock, is_mothership_first, is_heard):
    """どちらが先に反応しても、母艦が聞き取れたかで決める。"""
    if is_mothership_first:
        calls.begin()
    clock.now += 0.2
    started_at = calls.now()
    if not is_mothership_first:
        calls.begin()
    clock.now += 3
    calls.end_recording()
    calls.settle(is_heard)
    calls.settle(not is_heard)
    assert calls.supersedes(started_at) is is_heard


def test_earlier_conversation_does_not_block_a_new_call(calls, clock):
    """母艦が前の発話を録り終えた後に、端末だけが聞いた呼びかけは、端末が答える。"""
    calls.begin()
    calls.end_recording()
    clock.now += 1
    assert calls.supersedes(calls.now()) is False


def test_waits_for_the_verdict(calls):
    """母艦が録音中なら、結果が出るまで待つ。"""
    started_at = calls.now()
    calls.begin()
    timer = threading.Timer(0.05, calls.settle, args=(False,))
    timer.start()
    assert calls.supersedes(started_at, timeout=5) is False
    timer.join()


def test_unsettled_call_goes_to_the_mothership_after_the_timeout(calls):
    """結果が出ないまま上限を過ぎたら、母艦を優先する。"""
    calls.begin()
    assert calls.supersedes(calls.now(), timeout=0.01) is True


def test_stuck_recording_expires(calls, clock):
    """録音の終わりが届かなくても、端末の発話を捨て続けない。"""
    calls.begin()
    clock.now += MAX_RECORDING_SECONDS + 1
    assert calls.supersedes(calls.now(), timeout=0.01) is False


def test_resent_call_is_compared_with_the_time_it_was_spoken(calls, clock):
    """送り直しが遅れて届いても、話していた期間と重なる録音だけで決める。"""
    calls.begin()
    clock.now += 3
    calls.settle(True)
    clock.now += 2
    spoken_after = calls.now()
    clock.now += 2
    spoken_until = calls.now()
    clock.now += 5
    calls.begin()
    calls.settle(True)
    clock.now += 3
    assert calls.supersedes(spoken_after, spoken_until) is False, "前後の別の呼びかけでは捨てない"
    assert calls.supersedes(spoken_after - 4, spoken_until) is True, "後に別の録音があっても、同じ呼びかけは見分ける"


def test_recording_without_a_result_is_closed_by_the_next_call(calls, clock):
    """結果が出ないまま次の録音が始まったら、前の呼びかけは端末に任せる。"""
    started_at = calls.now()
    calls.begin()
    clock.now += 5
    ended_at = calls.now()
    clock.now += 1
    calls.begin()
    assert calls.supersedes(started_at, ended_at) is False


class Harness:
    """呼びかけの発話を、偽の stt-gateway と母艦の状態で動かす。"""

    def __init__(
        self, calls: MothershipCalls, transcript: str = "天気は", accept_text: Callable[[str], str | None] = str
    ) -> None:
        """文字起こしの結果と呼びかけの確かめ方を決めて、発話を作る。"""
        self.utterance = Mock(failed=True)
        self.utterance.finish.return_value = transcript
        self.status = Mock()
        self.status.current_generation.return_value = 7
        self.on_accepted = Mock()
        self.sent: list[dict[str, object]] = []
        self.backchannel = None

        def open_stt(on_backchannel):
            """相槌の受け手を控えて、発話を返す。"""
            self.backchannel = on_backchannel
            return self.utterance

        ports = TerminalStreamPorts(
            open_stt=open_stt,
            backchannel_audio=lambda text: b"wav",
            run_turn=lambda transcript, first_reply: iter([{"event": "done", "text": transcript}]),
            claim_turn=lambda turn_id: True,
            show_status=Mock(),
            finish_status=Mock(),
            ack_timeout_seconds=1.0,
        )
        called = CalledTurn(calls, self.status, accept_text, self.on_accepted)
        self.turn = TerminalStreamTurn(called.ports(ports), "turn-1", self.sent.append)
        assert self.turn.start()

    def finish(self) -> list[dict[str, object]]:
        """発話を終えて、端末へ返すイベントを集める。"""
        return list(self.turn.finish())


def test_terminal_answers_when_only_it_heard_the_call(calls):
    """端末だけが聞いたら、相槌も返事も端末へ送り、決まった後に母艦の状態と声の出力先を変える。"""
    harness = Harness(calls)
    harness.status.set.assert_not_called()
    harness.on_accepted.assert_not_called()
    harness.backchannel("うん", 2_000)
    assert [event["event"] for event in harness.sent] == ["backchannel"]
    assert harness.finish() == [{"event": "done", "text": "天気は"}]
    harness.on_accepted.assert_called_once()
    harness.status.finish.assert_called_once_with(7)


@pytest.mark.parametrize("transcript", ["天気は", ""])
def test_terminal_stays_silent_when_the_mothership_heard_the_call(calls, transcript):
    """母艦も聞いていたら、相槌も返事もエラーも出さず、母艦の状態と声の出力先に触らない。"""
    harness = Harness(calls, transcript)
    calls.begin()
    harness.backchannel("うん", 2_000)
    assert harness.sent == []
    calls.settle(True)
    assert [event["event"] for event in harness.finish()] == ["superseded"]
    harness.on_accepted.assert_not_called()
    harness.status.set.assert_not_called()
    harness.status.finish.assert_not_called()
    harness.utterance.close.assert_called_once()


def test_cancelled_call_leaves_the_mothership_alone(calls):
    """端末が取り消した呼びかけは、母艦の状態を変えない。"""
    harness = Harness(calls)
    harness.turn.cancel()
    harness.status.finish.assert_not_called()


def test_terminal_ignores_a_call_that_fails_the_check(calls):
    """呼びかけの確かめを通らなければ、エージェントへ渡さず、エラーも出さずに終える。声の出力先も変えない。"""
    harness = Harness(calls, accept_text=lambda _transcript: None)
    assert harness.finish() == [{"event": "done", "text": ""}]
    harness.on_accepted.assert_not_called()


def test_terminal_passes_the_checked_text(calls):
    """確かめを通ったら、呼びかけを除いた本文を会話へ渡す。"""
    harness = Harness(calls, "アルゴス、天気は", accept_text=lambda transcript: transcript.removeprefix("アルゴス、"))
    assert harness.finish() == [{"event": "done", "text": "天気は"}]
    harness.on_accepted.assert_called_once()
