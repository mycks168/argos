"""ARGOSが自分から鳴らす音を、最後に使われた端末（母艦か端末）へ届ける。

母艦とスマホなどの端末は同じスロットと会話を共有するため、通知の読み上げなどを
両方で鳴らさず、利用者がいる側（最後に音声で操作した側）の1か所だけで鳴らす。
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

log = logging.getLogger(__name__)

SpeechTarget = Literal["mothership", "terminal"]

# 端末が受け取りきれない間に、知らせをためておく上限。あふれた分は捨てる（古い知らせは鳴らしても意味が薄い）。
DEFAULT_MAX_PENDING_NOTICES = 32
# つなぎ直した端末へ送り直すために、知らせをとっておく時間。これより古い知らせは、今さら鳴らしても役に立たない。
NOTICE_RETENTION_SECONDS = 600
# どこまで受け取ったかを伝えてこない端末へ、送り直す範囲。端末が切断に気づくまで（生存確認3回分の45秒）と、
# つなぎ直すまでの時間を覆う。長くすると、受け取り済みの知らせが2回鳴りやすくなる。
RESEND_WINDOW_SECONDS = 60


class SpeechRoute:
    """最後に使われた端末を覚える。起動時は母艦。"""

    def __init__(self) -> None:
        """母艦を鳴らす先にして始める。"""
        self._lock = threading.Lock()
        self._target: SpeechTarget = "mothership"

    def use_mothership(self) -> None:
        """母艦で音声の操作があった。"""
        self._set("mothership")

    def use_terminal(self) -> None:
        """端末で音声の操作があった。"""
        self._set("terminal")

    def is_terminal(self) -> bool:
        """鳴らす先が端末ならTrueを返す。"""
        with self._lock:
            return self._target == "terminal"

    def _set(self, target: SpeechTarget) -> None:
        """鳴らす先を変え、変わったときだけ記録する。"""
        with self._lock:
            changed = self._target != target
            self._target = target
        if changed:
            log.info("ARGOSから鳴らす音の出力先を切り替えました: %s", target)


@dataclass(frozen=True)
class _KeptNotice:
    """送り直しのためにとっておく知らせ。"""

    notice_id: int
    published_at_seconds: float
    event: dict[str, object]


class TerminalNoticeHub:
    """端末の通知ストリーム（`GET /api/terminal/notices`）へ、知らせを配る。

    通信が切れても、次に書き込むまで切れたとは分からない。送ったつもりの知らせが届いていないことがあるため、
    最近の知らせをとっておき、つなぎ直した端末へ送り直す。
    """

    def __init__(
        self, max_pending: int = DEFAULT_MAX_PENDING_NOTICES, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """つながっている通知ストリームの受け口を空にして始める。"""
        self._lock = threading.Lock()
        self._listeners: list[queue.Queue[dict[str, object]]] = []
        self._max_pending = max(1, max_pending)
        self._clock = clock
        self._kept: deque[_KeptNotice] = deque(maxlen=self._max_pending)
        # 時刻から数え始め、再起動の前に渡した番号より必ず大きくする。
        self._last_notice_id = time.time_ns() // 1_000_000

    def subscribe(self, last_notice_id: int | None = None) -> queue.Queue[dict[str, object]]:
        """通知ストリームを1本つなぎ、知らせが届く受け口を返す。届いていないかもしれない知らせを先に入れておく。

        last_notice_id は、端末が最後に受け取った知らせの番号。分からなければ None にし、直前の知らせを送り直す。
        """
        listener: queue.Queue[dict[str, object]] = queue.Queue(maxsize=self._max_pending)
        with self._lock:
            missed = self._missed_notices(last_notice_id)
            for event in missed:
                listener.put_nowait(event)
            self._listeners.append(listener)
        if missed:
            log.info("つながった端末へ、最近の知らせを%d件送り直します", len(missed))
        return listener

    def _missed_notices(self, last_notice_id: int | None) -> list[dict[str, object]]:
        """端末に届いていないかもしれない知らせを、古い順に返す。"""
        self._forget_old_notices()
        if last_notice_id is not None:
            return [notice.event for notice in self._kept if notice.notice_id > last_notice_id]
        oldest_seconds = self._clock() - RESEND_WINDOW_SECONDS
        return [notice.event for notice in self._kept if notice.published_at_seconds >= oldest_seconds]

    def _forget_old_notices(self) -> None:
        """とっておく時間を過ぎた知らせを捨てる。"""
        oldest_seconds = self._clock() - NOTICE_RETENTION_SECONDS
        while self._kept and self._kept[0].published_at_seconds < oldest_seconds:
            self._kept.popleft()

    def unsubscribe(self, listener: queue.Queue[dict[str, object]]) -> None:
        """通知ストリームを外す。外し済みでもよい。"""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def has_listeners(self) -> bool:
        """通知ストリームが1本でもつながっていればTrueを返す。"""
        with self._lock:
            return bool(self._listeners)

    def publish(self, event: dict[str, object]) -> int:
        """知らせに番号（id）を付け、つながっているすべての通知ストリームへ送り、送れた本数を返す。

        つながっている端末がなくても、つなぎ直したときに送れるようにとっておく。
        """
        delivered = 0
        with self._lock:
            self._forget_old_notices()
            self._last_notice_id += 1
            numbered_event = {**event, "id": self._last_notice_id}
            self._kept.append(_KeptNotice(self._last_notice_id, self._clock(), numbered_event))
            # 送り直しと新しい知らせが重複したり抜けたりしないよう、配り終えるまで受け口の追加を待たせる。
            for listener in self._listeners:
                try:
                    listener.put_nowait(numbered_event)
                    delivered += 1
                except queue.Full:
                    log.warning("端末が知らせを受け取りきれないため、1件捨てました")
        return delivered
