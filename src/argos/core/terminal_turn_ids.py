"""端末の発話 ID のうち、エージェントへ渡したものを覚える。

LTE で途中が切れた端末は、同じ発話を `POST /api/terminal/turn` で送り直す。ストリーミングの側で
すでにエージェントへ渡していたときに、同じ発話を二重に渡さないため。
"""

from __future__ import annotations

import threading
from collections import OrderedDict

# 覚えておく件数。送り直しは数十秒以内に来るため、直近の分だけで足りる。
REMEMBERED_TURN_IDS = 200


class TerminalTurnIds:
    """エージェントへ渡した発話 ID を、直近の一定件数だけ覚える。"""

    def __init__(self, limit: int = REMEMBERED_TURN_IDS) -> None:
        """覚えておく件数を保持する。"""
        self._limit = limit
        self._claimed: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def claim(self, turn_id: str) -> bool:
        """発話 ID を受け取り済みにする。初めてならTrue、受け取り済みならFalseを返す。"""
        with self._lock:
            if turn_id in self._claimed:
                return False
            self._claimed[turn_id] = None
            while len(self._claimed) > self._limit:
                self._claimed.popitem(last=False)
            return True
