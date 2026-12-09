"""ARGOSが自分から鳴らす音を、最後に使われた端末（母艦か端末）へ届ける。

母艦とスマホなどの端末は同じスロットと会話を共有するため、通知の読み上げなどを
両方で鳴らさず、利用者がいる側（最後に音声で操作した側）の1か所だけで鳴らす。
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Literal

log = logging.getLogger(__name__)

SpeechTarget = Literal["mothership", "terminal"]

# 端末が受け取りきれない間に、知らせをためておく上限。あふれた分は捨てる（古い知らせは鳴らしても意味が薄い）。
DEFAULT_MAX_PENDING_NOTICES = 32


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


class TerminalNoticeHub:
    """端末の通知ストリーム（`GET /api/terminal/notices`）へ、知らせを配る。"""

    def __init__(self, max_pending: int = DEFAULT_MAX_PENDING_NOTICES) -> None:
        """つながっている通知ストリームの受け口を空にして始める。"""
        self._lock = threading.Lock()
        self._listeners: list[queue.Queue[dict[str, object]]] = []
        self._max_pending = max(1, max_pending)

    def subscribe(self) -> queue.Queue[dict[str, object]]:
        """通知ストリームを1本つなぎ、知らせが届く受け口を返す。"""
        listener: queue.Queue[dict[str, object]] = queue.Queue(maxsize=self._max_pending)
        with self._lock:
            self._listeners.append(listener)
        return listener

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
        """つながっているすべての通知ストリームへ知らせを送り、送れた本数を返す。"""
        with self._lock:
            listeners = list(self._listeners)
        delivered = 0
        for listener in listeners:
            try:
                listener.put_nowait(event)
                delivered += 1
            except queue.Full:
                log.warning("端末が知らせを受け取りきれないため、1件捨てました")
        return delivered
