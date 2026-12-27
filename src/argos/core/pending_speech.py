"""スロットごとに、まだ読み上げていない応答を預かる置き場。"""

from __future__ import annotations

import threading


class PendingSlotSpeech:
    """スロットキーごとに、あとで読み上げる応答を1つ預かる。"""

    def __init__(self) -> None:
        """空の置き場を作る。Runner の回収と読み上げは別のスレッドから触るのでロックで守る。"""
        self._texts: dict[str, str] = {}
        self._lock = threading.Lock()

    def put(self, slot_key: str, text: str) -> None:
        """スロットの応答を、預かっているものと置き換える。"""
        with self._lock:
            self._texts[slot_key] = text

    def append(self, slot_key: str, text: str) -> None:
        """スロットの応答を、預かっているものの後ろへ改行でつなぐ。"""
        with self._lock:
            previous = self._texts.get(slot_key, "")
            self._texts[slot_key] = previous + "\n" + text if previous else text

    def peek(self, slot_key: str) -> str:
        """預かっている応答を、取り出さずに返す。無ければ空文字。"""
        with self._lock:
            return self._texts.get(slot_key, "")

    def take(self, slot_key: str) -> str:
        """預かっている応答を取り出して返す。無ければ空文字。"""
        with self._lock:
            return self._texts.pop(slot_key, "")

    def is_empty(self) -> bool:
        """どのスロットの応答も預かっていなければTrueを返す。"""
        with self._lock:
            return not self._texts
