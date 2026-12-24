"""表示状態が変わったことを、画面（SSE）の購読者へ版の番号で知らせる。

`DashboardState` のロックの中だけで使う。自分ではロックを持たない。
"""

from __future__ import annotations

import queue

# 購読者は最新の版だけ分かればよいので、待ちは1件にして古い知らせを積まない
SUBSCRIBER_QUEUE_SIZE = 1


class ChangeFeed:
    """変わるたびに上がる版の番号と、それを受け取る購読者。"""

    def __init__(self) -> None:
        """版0・購読者なしから始める。"""
        self.revision = 0
        self._subscribers: set[queue.Queue[int]] = set()

    def subscribe(self) -> queue.Queue[int]:
        """購読者を足し、版の番号が届く待ち行列を返す。"""
        subscriber: queue.Queue[int] = queue.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[int]) -> None:
        """購読者を外す。"""
        self._subscribers.discard(subscriber)

    def publish(self) -> None:
        """版を上げて購読者へ知らせる。まだ前の知らせを読んでいない購読者には送らない。"""
        self.revision += 1
        for subscriber in self._subscribers:
            try:
                subscriber.put_nowait(self.revision)
            except queue.Full:
                continue
