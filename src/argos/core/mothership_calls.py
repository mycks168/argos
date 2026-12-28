"""母艦のマイクが受け取った呼びかけを覚え、端末に届いた同じ呼びかけを母艦に譲らせる。

母艦とスマホが同じ部屋にあると、1回の「アルゴス」に両方が反応する。母艦がある場所では母艦が答える。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

# 母艦の聞き取りの結果を待つ上限。端末が文字起こしを待つ上限（15秒）より短くする。
VERDICT_TIMEOUT_SECONDS = 10.0
# 録音の終わりが届かないまま録音中とみなす上限。録音の上限（60秒）より少し長くする。
MAX_RECORDING_SECONDS = 70.0

_NEVER = float("-inf")


class MothershipCalls:
    """母艦が最後に受け取った呼びかけの、録音の期間と聞き取りの結果。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """時計を受け取り、呼びかけがない状態で始める。"""
        self._clock = clock
        self._condition = threading.Condition()
        self._recording_since: float | None = None
        self._recorded_until = _NEVER
        self._is_heard: bool | None = False

    def now(self) -> float:
        """重なりの判定に使う時刻を返す。"""
        return self._clock()

    def begin(self) -> None:
        """母艦が呼びかけ（追いかけ受付の発話を含む）の録音を始めた。"""
        with self._condition:
            self._recording_since = self._clock()
            self._is_heard = None

    def end_recording(self) -> None:
        """母艦が発話を録り終えた。"""
        with self._condition:
            self._finish_recording()

    def settle(self, is_heard: bool) -> None:
        """母艦が発話を聞き取れたかを決める。1回の呼びかけで最初に決めた結果だけを使う。"""
        with self._condition:
            self._finish_recording()
            if self._is_heard is None:
                self._is_heard = is_heard
            self._condition.notify_all()

    def overlaps(self, started_at: float) -> bool:
        """started_at から今までの間に、母艦も呼びかけを受け取っていればTrueを返す。"""
        with self._condition:
            return self._overlaps(started_at)

    def supersedes(self, started_at: float, timeout: float = VERDICT_TIMEOUT_SECONDS) -> bool:
        """started_at からの端末の発話を、母艦に譲るならTrueを返す。重なっていれば、母艦の聞き取りの結果を待つ。

        母艦が聞き取れなかったときまで譲ると、どちらも答えなくなるため、そのときは譲らない。
        """
        with self._condition:
            if not self._overlaps(started_at):
                return False
            self._condition.wait_for(lambda: self._is_heard is not None, timeout)
            return self._is_heard is not False

    def _finish_recording(self) -> None:
        """録音中なら、録音の期間を閉じる。"""
        if self._recording_since is not None:
            self._recording_since = None
            self._recorded_until = self._clock()

    def _overlaps(self, started_at: float) -> bool:
        """母艦の録音が、started_at からの発話と重なるかを返す。"""
        since = self._recording_since
        is_recording = since is not None and self._clock() - since < MAX_RECORDING_SECONDS
        return is_recording or self._recorded_until >= started_at
