"""母艦のマイクが受け取った呼びかけを覚え、端末に届いた同じ呼びかけを母艦に譲らせる。

母艦とスマホが同じ部屋にあると、1回の「アルゴス」に両方が反応する。母艦がある場所では母艦が答える。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

# 母艦の聞き取りの結果を待つ上限。端末が文字起こしを待つ上限（15秒）より短くする。
VERDICT_TIMEOUT_SECONDS = 10.0
# 録音の終わりが届かないまま録音中とみなす上限。録音の上限（60秒）より少し長くする。
MAX_RECORDING_SECONDS = 70.0

# 覚えておく録音の数。端末の送り直し（話し終えてから最長20秒ほど）の間に、母艦が受け取りうる数より多くする。
MAX_REMEMBERED_CALLS = 8


@dataclass
class _Call:
    """母艦が受け取った呼びかけ1回。録音中は ended_at、結果が出る前は is_heard が None。"""

    began_at: float
    ended_at: float | None = None
    is_heard: bool | None = None

    def overlaps(self, started_at: float, ended_at: float) -> bool:
        """録音した期間が、started_at から ended_at までの発話と重なるかを返す。"""
        recorded_until = self.began_at + MAX_RECORDING_SECONDS if self.ended_at is None else self.ended_at
        return self.began_at <= ended_at and recorded_until >= started_at


class MothershipCalls:
    """母艦が最近受け取った呼びかけの、録音の期間と聞き取りの結果。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """時計を受け取り、呼びかけがない状態で始める。"""
        self._clock = clock
        self._condition = threading.Condition()
        self._calls: deque[_Call] = deque(maxlen=MAX_REMEMBERED_CALLS)

    def now(self) -> float:
        """重なりの判定に使う時刻を返す。"""
        return self._clock()

    def begin(self) -> None:
        """母艦が呼びかけ（追いかけ受付の発話を含む）の録音を始めた。"""
        with self._condition:
            # 結果が出ないまま次が始まった録音は、聞き取れなかったものとして閉じる。
            self._settle_latest(False)
            self._calls.append(_Call(self._clock()))

    def end_recording(self) -> None:
        """母艦が発話を録り終えた。"""
        with self._condition:
            self._end_latest()

    def settle(self, is_heard: bool) -> None:
        """母艦が発話を聞き取れたかを決める。1回の呼びかけで最初に決めた結果だけを使う。"""
        with self._condition:
            self._settle_latest(is_heard)

    def overlaps(self, started_at: float) -> bool:
        """started_at から今までの間に、母艦も呼びかけを受け取っていればTrueを返す。"""
        with self._condition:
            return bool(self._overlapping(started_at, self._clock()))

    def supersedes(
        self, started_at: float, ended_at: float | None = None, timeout: float = VERDICT_TIMEOUT_SECONDS
    ) -> bool:
        """started_at から ended_at（省略は今）までの端末の発話を、母艦に譲るならTrueを返す。

        重なっていれば、母艦の聞き取りの結果を待つ。
        母艦が聞き取れなかったときまで譲ると、どちらも答えなくなるため、そのときは譲らない。
        """
        with self._condition:
            calls = self._overlapping(started_at, self._clock() if ended_at is None else ended_at)
            self._condition.wait_for(lambda: all(call.is_heard is not None for call in calls), timeout)
            return any(call.is_heard is not False for call in calls)

    def _overlapping(self, started_at: float, ended_at: float) -> list[_Call]:
        """録音が、started_at から ended_at までの発話と重なる呼びかけを返す。"""
        return [call for call in self._calls if call.overlaps(started_at, ended_at)]

    def _end_latest(self) -> None:
        """最後の呼びかけが録音中なら、録音の期間を閉じる。"""
        if self._calls and self._calls[-1].ended_at is None:
            self._calls[-1].ended_at = self._clock()

    def _settle_latest(self, is_heard: bool) -> None:
        """最後の呼びかけの結果がまだなら決めて、待っている端末の発話に知らせる。"""
        self._end_latest()
        if self._calls and self._calls[-1].is_heard is None:
            self._calls[-1].is_heard = is_heard
        self._condition.notify_all()
