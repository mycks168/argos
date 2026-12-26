"""録音しながら stt-gateway へ送る発話を、録音の始まりから終わりまで1つだけ持つ。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from argos.services.stt.stream import SttStreamClient, SttStreamUtterance

log = logging.getLogger(__name__)


class UtteranceStreamHolder:
    """録音中の発話のストリームを持つ。PTT とウェイクワードの録音で共有する。"""

    def __init__(self, client: SttStreamClient | None, on_backchannel: Callable[[str], object]) -> None:
        """ストリーミングの送り先と、届いた相槌を渡す先を受け取る。client が None なら送らない。"""
        self._client = client
        self._on_backchannel = on_backchannel
        self._stream: SttStreamUtterance | None = None
        self._lock = threading.Lock()

    @property
    def is_enabled(self) -> bool:
        """ストリーミングで送る設定ならTrueを返す。"""
        return self._client is not None

    def open(self, sample_rate: int) -> SttStreamUtterance | None:
        """新しい発話の送信を始める。使わない設定か、始められなければNoneを返す。前の発話は閉じる。"""
        if self._client is None:
            return None
        try:
            stream = self._client.open(sample_rate, on_backchannel=lambda text, _offset_ms: self._on_backchannel(text))
        except Exception:
            log.exception("stt-gateway へのストリーミング送信を始められませんでした")
            stream = None
        with self._lock:
            previous, self._stream = self._stream, stream
        if previous is not None:
            previous.close()
        return stream

    def take(self) -> SttStreamUtterance | None:
        """録音中の発話のストリームを取り出す（以後、録音中の音声は渡さない）。"""
        with self._lock:
            stream, self._stream = self._stream, None
        return stream

    def discard(self) -> None:
        """録音の破棄に合わせて、送りかけの発話を閉じる。"""
        stream = self.take()
        if stream is not None:
            stream.close()

    def feed(self, data: bytes, pre_roll: bool = False) -> None:
        """録音している音声を送る。pre_roll は検知より前の音声で、即時の判定には使わない。"""
        with self._lock:
            stream = self._stream
        if stream is not None:
            stream.feed(data, live=not pre_roll)
