"""端末からのストリーミング（WebSocket `/api/terminal/stream`）の、1 回の PTT のやりとりを進める。

端末は start → Opus のパケット（押している間）→ end（または cancel）を送り、母艦は started・相槌・
文字起こし・返事のイベントを返す。イベントの中身は `POST /api/terminal/turn` の SSE と同じ。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Protocol

from argos.services.dashboard.websocket_channel import (
    ServerWebSocket,
    WebSocketClosedError,
)

log = logging.getLogger(__name__)

# 接続してから start が届くまでの待ち時間。
START_TIMEOUT_SECONDS = 10.0
# start から end までの間に、何も届かないまま待つ上限。過ぎたら発話を閉じて母艦の状態を元に戻す。
IDLE_TIMEOUT_SECONDS = 30.0
# 端末が作る発話 ID の形（UUID を含む）。ヘッダーや JSON から来るため、形を限る。
TURN_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,64}$")

TurnEvent = dict[str, object]


class StreamTurn(Protocol):
    """1 回の PTT の発話（ARGOS 本体が実装する）。"""

    def start(self) -> bool:
        """stt-gateway の発話を始める。使えなければ False を返す。"""

    def feed(self, packet: bytes) -> None:
        """Opus のパケットを 1 つ渡す。"""

    def finish(self) -> Iterator[TurnEvent]:
        """発話を終え、端末ターンのイベントを返す。"""

    def cancel(self) -> None:
        """エージェントへは何も渡さずに閉じる。"""


class StreamTurnFactory(Protocol):
    """発話を作る口（ARGOS 本体の端末 API が実装する）。"""

    def open_stream_turn(
        self, turn_id: str, slot: tuple[str, str], send_event: Callable[[TurnEvent], object]
    ) -> StreamTurn:
        """発話 ID・スロット・イベントを端末へ送る関数を渡して、発話を作る。"""


@dataclass(frozen=True)
class StreamStart:
    """端末が最初に送る start の中身。"""

    turn_id: str
    slot: tuple[str, str]
    wants_opus: bool


class StartError(ValueError):
    """start が読めない・規則に合わないときに送出する。"""


def is_valid_turn_id(value: str) -> bool:
    """発話 ID として受け付ける形ならTrueを返す。"""
    return bool(TURN_ID_PATTERN.fullmatch(value))


def parse_start(message: str | bytes) -> StreamStart:
    """start のメッセージを読む。規則に合わなければ StartError を送出する。"""
    if not isinstance(message, str):
        raise StartError("最初に start を送ってください")
    try:
        payload = json.loads(message)
    except ValueError as exc:
        raise StartError("start を JSON として読めません") from exc
    if not isinstance(payload, dict) or payload.get("type") != "start":
        raise StartError("最初に start を送ってください")
    turn_id = str(payload.get("turn_id", ""))
    if not is_valid_turn_id(turn_id):
        raise StartError("turn_id が不正です")
    name = str(payload.get("name", "")).strip()
    provider = str(payload.get("provider", "")).strip()
    if bool(name) != bool(provider):
        raise StartError("スロット名とproviderは両方指定してください")
    return StreamStart(turn_id=turn_id, slot=(name, provider), wants_opus=payload.get("audio") == "opus")


def serve_terminal_stream(
    channel: ServerWebSocket,
    factory: StreamTurnFactory,
    encode_opus: Callable[[TurnEvent], TurnEvent],
    should_drop: Callable[[TurnEvent], bool],
) -> None:
    """1 回の PTT のやりとりを最後まで進め、接続を閉じる。should_drop が真のイベントは送らない。"""
    try:
        start = parse_start(channel.receive(START_TIMEOUT_SECONDS))
    except StartError as exc:
        _send_quietly(channel, {"event": "error", "message": str(exc)})
        channel.close()
        return
    except (TimeoutError, WebSocketClosedError) as exc:
        log.info("端末のストリーミングが始まりませんでした: %s", exc)
        channel.close()
        return
    def send(event: TurnEvent) -> bool:
        """送らないと決めたイベントは送ったことにして済ませ、それ以外は端末へ送る。"""
        if should_drop(event):
            return True
        return _send_quietly(channel, event)

    turn = factory.open_stream_turn(start.turn_id, start.slot, send)
    if not turn.start():
        _send_quietly(channel, {"event": "error", "code": "stt_unavailable", "message": "stt-gateway のストリーミングを使えません"})
        channel.close()
        return
    _send_quietly(channel, {"event": "started"})
    if not _relay_audio(channel, turn):
        turn.cancel()
        channel.close()
        return
    convert = encode_opus if start.wants_opus else _as_is
    for event in turn.finish():
        if not send(convert(event)):
            # 切れても、エージェントの処理は最後まで進める（返事はダッシュボードに残る）。
            continue
    channel.close()


def _relay_audio(channel: ServerWebSocket, turn: StreamTurn) -> bool:
    """end までの音声を発話へ渡す。end ならTrue、取り消し・切断・時間切れならFalseを返す。"""
    while True:
        try:
            message = channel.receive(IDLE_TIMEOUT_SECONDS)
        except (TimeoutError, WebSocketClosedError) as exc:
            log.info("端末のストリーミングを途中で閉じます: %s", exc)
            return False
        if isinstance(message, bytes):
            turn.feed(message)
            continue
        kind = _message_type(message)
        if kind == "end":
            return True
        if kind == "cancel":
            log.info("端末が発話を取り消しました")
            return False
        log.warning("端末から想定外のメッセージを受け取りました: %s", message[:200])


def _message_type(message: str) -> str:
    """テキストのメッセージの type を返す。読めなければ空文字。"""
    try:
        payload = json.loads(message)
    except ValueError:
        return ""
    return str(payload.get("type", "")) if isinstance(payload, dict) else ""


def _send_quietly(channel: ServerWebSocket, event: TurnEvent) -> bool:
    """イベントを送る。切れていれば False を返す。"""
    try:
        channel.send_json(event)
        return True
    except (WebSocketClosedError, OSError):
        return False


def _as_is(event: TurnEvent) -> TurnEvent:
    """イベントをそのまま返す。"""
    return event
