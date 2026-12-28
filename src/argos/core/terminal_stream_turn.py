"""端末から押している間の音声を受け取り、stt-gateway のストリーミングで文字起こしして端末ターンへ渡す。

母艦のマイクと同じく、話している最中の相槌と、stt-gateway が作る最初の返事を使う。
相槌は母艦では鳴らさず、端末へ送る。文字起こしの後は `POST /api/terminal/turn` に文字を送ったときと
同じ処理に入る。
"""

from __future__ import annotations

import base64
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from argos.services.dashboard.status_labels import StatusCode
from argos.services.stt.stream import SttStreamUtterance
from argos.services.stt.stream_settings import SttStreamError

log = logging.getLogger(__name__)

# 端末が送る Opus の 1 パケットの長さ（ミリ秒）。
PACKET_DURATION_MS = 20
STT_UNAVAILABLE = "stt_unavailable"
DUPLICATE_TURN = "duplicate"

TurnEvent = dict[str, object]


def _never_superseded() -> bool:
    """PTT の発話は、母艦に譲らない。"""
    return False


def _accept_as_is(transcript: str) -> str | None:
    """PTT の発話は、話す意思がはっきりしているので、そのまま会話へ渡す。"""
    return transcript


@dataclass(frozen=True)
class TerminalStreamPorts:
    """ストリーミングの発話を進めるのに使う、ARGOS 本体の機能。

    open_stt: 相槌の受け手を渡して stt-gateway の発話を始める。使えなければ None。
    backchannel_audio: 相槌の文言から、端末で鳴らす音声を作る。送らないなら None。
    run_turn: 文字起こしと最初の返事の取り出し方を渡し、端末ターンのイベントを返す。
    claim_turn: 発話 ID を受け取り済みにする。受け取り済みなら False。
    show_status / finish_status: 母艦の状態（家の画面にも出る）を変える・元に戻す。
    ack_timeout_seconds: 最初の返事を待つ時間。
    is_superseded: 同じ発話に母艦が答えるため、端末の発話を捨てるなら True。
    accept_text: 文字起こしから会話へ渡す本文を返す。呼びかけでない・話しかけでないなら None。
    """

    open_stt: Callable[[Callable[[str, int], None]], SttStreamUtterance | None]
    backchannel_audio: Callable[[str], bytes | None]
    run_turn: Callable[[str, Callable[[], str | None] | None], Iterator[TurnEvent]]
    claim_turn: Callable[[str], bool]
    show_status: Callable[[StatusCode], None]
    finish_status: Callable[[], None]
    ack_timeout_seconds: float
    is_superseded: Callable[[], bool] = _never_superseded
    accept_text: Callable[[str], str | None] = _accept_as_is


class TerminalStreamTurn:
    """1 回の PTT の発話。start → feed（押している間）→ finish か cancel の順に呼ぶ。"""

    def __init__(self, ports: TerminalStreamPorts, turn_id: str, send_event: Callable[[TurnEvent], object]) -> None:
        """使う機能、発話 ID、相槌を端末へ送る関数を保持する。send_event は別スレッドから呼ばれる。"""
        self._ports = ports
        self._turn_id = turn_id
        self._send_event = send_event
        self._utterance: SttStreamUtterance | None = None
        self._is_ended = threading.Event()

    def start(self) -> bool:
        """stt-gateway の発話を始め、母艦の状態を「録音中」にする。使えなければ False を返す。"""
        utterance = self._ports.open_stt(self._on_backchannel)
        if utterance is None:
            return False
        self._utterance = utterance
        self._ports.show_status("listening")
        return True

    def feed(self, packet: bytes) -> None:
        """端末の Opus パケットを 1 つ、作り直さずに stt-gateway へ流す。"""
        if self._utterance is not None and not self._is_ended.is_set():
            self._utterance.feed_packet(packet, PACKET_DURATION_MS)

    def finish(self) -> Iterator[TurnEvent]:
        """発話を終え、文字起こしの後の端末ターンのイベントを順に返す。"""
        self._is_ended.set()
        utterance = self._utterance
        if utterance is None:
            yield _error(STT_UNAVAILABLE, "stt-gateway のストリーミングを使えません")
            return
        try:
            transcript = self._transcribe(utterance)
            if self._ports.is_superseded():
                yield {"event": "superseded", "message": "ARGOS 本体が答えます"}
            elif transcript is None:
                yield _error(STT_UNAVAILABLE, "文字起こし結果を受け取れませんでした")
            elif not transcript:
                yield {"event": "error", "message": "音声を認識できませんでした"}
            else:
                yield from self._respond(transcript, utterance)
        finally:
            utterance.close()
            # 端末ターンが状態を戻した後でも、古い世代の指示として無視されるだけなので、もう一度呼んでよい。
            self._ports.finish_status()

    def _respond(self, transcript: str, utterance: SttStreamUtterance) -> Iterator[TurnEvent]:
        """確かめを通った発話を、端末のターンとして進める。"""
        text = self._ports.accept_text(transcript)
        if text is None:
            # 呼びかけでない声に答えないだけなので、エラー音を鳴らさずに終えさせる。
            yield {"event": "done", "text": ""}
        elif not self._ports.claim_turn(self._turn_id):
            log.info("送り直しで受け取り済みの発話のため、エージェントへ渡しません: %s", self._turn_id)
            yield _error(DUPLICATE_TURN, "この発話は受け取り済みです")
        else:
            yield from self._ports.run_turn(text, self._first_reply(utterance))

    def cancel(self) -> None:
        """取り消し・切断のとき、エージェントへは何も渡さずに閉じ、母艦の状態を元に戻す。"""
        self._is_ended.set()
        if self._utterance is not None:
            self._utterance.close()
        self._ports.finish_status()

    def _transcribe(self, utterance: SttStreamUtterance) -> str | None:
        """文字起こしを待つ。得られなければ None を返す。"""
        self._ports.show_status("transcribing")
        try:
            return utterance.finish()
        except SttStreamError as exc:
            log.warning("端末のストリーミング文字起こしに失敗しました: %s", exc)
            return None

    def _first_reply(self, utterance: SttStreamUtterance) -> Callable[[], str | None] | None:
        """stt-gateway の最初の返事を待って取り出す関数を返す。使えなければ None。"""
        if utterance.failed:
            return None
        timeout = self._ports.ack_timeout_seconds
        return lambda: utterance.wait_ack(timeout)

    def _on_backchannel(self, text: str, offset_ms: int) -> None:
        """話している最中の相槌を、音声にして端末へ送る。離した後に届いたものは送らない。"""
        if self._is_ended.is_set():
            return
        audio = self._ports.backchannel_audio(text)
        if audio is None:
            return
        self._send_event({
            "event": "backchannel",
            "text": text,
            "offset_ms": offset_ms,
            "format": "wav",
            "data": base64.b64encode(audio).decode("ascii"),
        })


def _error(code: str, message: str) -> TurnEvent:
    """端末が送り直しを判断できるよう、code 付きの error を作る。"""
    return {"event": "error", "code": code, "message": message}
