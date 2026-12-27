"""stt-gateway の WebSocket /stream クライアント。

録音しながら音声を Opus の生パケットにして送り、話している最中の相槌（backchannel）、
文字起こし結果（transcript）、最初の返事（ack）を受け取る。1 つの発話ごとに
1 本の接続を張り、発話が終わって ack を受け取ったら閉じる。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from argos.value_types.json_types import JsonObject
from argos.value_types.json_values import to_float, to_optional_text

if TYPE_CHECKING:
    pass
from argos.services.stt.ack_options import AckOpenerPicker
from argos.services.stt.opus_encoding import (
    OpusPacket,
    packets_for,
    parse_bitrate,
)
from argos.services.stt.stream_settings import (
    StreamAudio,
    StreamConnection,
    StreamEndpoint,
    StreamOptions,
    SttStreamError,
    stream_url,
)

log = logging.getLogger(__name__)

TRANSCRIPT_TIMEOUT_SECONDS = 30.0
CONNECT_TIMEOUT_SECONDS = 3.0
# この error を受けたら、その発話の文字起こしは得られない。
FATAL_ERROR_CODES = frozenset({"transcribe_failed", "utterance_too_long", "unsupported_language", "invalid_state"})
_END = object()


class SttStreamUtterance:
    """1 つの発話について、音声の送信とイベントの受信を進める。

    feed() は録音のスレッドから呼ばれるため、すぐに戻る（キューへ積むだけ）。
    接続と送信は送信用スレッドで、イベントの受信は受信用スレッドで行う。
    """

    def __init__(
        self,
        *,
        endpoint: StreamEndpoint,
        audio: StreamAudio,
        options: StreamOptions | None = None,
        on_backchannel: Callable[[str, int], object] | None = None,
        openers: AckOpenerPicker | None = None,
    ) -> None:
        """接続先と音声の形式、相槌を受け取ったときの呼び出し先、start に付ける指定、書き出しの選び手を保持する。"""
        options = options or StreamOptions()
        self._openers = openers or AckOpenerPicker()
        self._url = endpoint.url
        self._token = endpoint.token
        self._language = endpoint.language
        self._connect = endpoint.connect
        self._sample_rate = int(audio.sample_rate)
        self._bitrate = int(audio.bitrate)
        self._encoder_factory = audio.encoder_factory
        self._on_backchannel = on_backchannel
        self._start_options = dict(options.start_options or {})
        self._backchannel_start_delay_ms = max(0.0, float(options.backchannel_start_delay_ms))
        self._started = False
        self._queue: queue.Queue[object] = queue.Queue()
        self._lock = threading.Lock()
        self._ws: StreamConnection | None = None
        self._closed = False
        self._ended = False
        self._error: Exception | None = None
        self._transcript: str | None = None
        self._ack: str | None = None
        self._transcript_ready = threading.Event()
        self._ack_ready = threading.Event()
        # 送った音声の長さ（ミリ秒）。録音前（ウェイクワードの前など）の音声への相槌を除くために使う。
        self._fed_ms = 0.0
        self._live_from_ms: float | None = None
        self._sender: threading.Thread | None = None
        # 調査用の記録。届いた相槌と、この発話で相槌を使えたか。
        self._backchannel_events: list[JsonObject] = []
        self._backchannel_available: bool | None = None
        self._backchannel_unavailable_reason: str | None = None

    @property
    def failed(self) -> bool:
        """接続や送信に失敗して、文字起こしを得られない状態ならTrueを返す。"""
        return self._error is not None

    def debug_summary(self) -> JsonObject:
        """調査用に、この発話の結果と、届いた相槌の記録を返す。"""
        return {
            "audio_ms": round(self._fed_ms),
            "live_from_ms": None if self._live_from_ms is None else round(self._live_from_ms),
            "transcript": self._transcript,
            "ack": self._ack,
            "error": None if self._error is None else str(self._error),
            "backchannel_available": self._backchannel_available,
            "backchannel_unavailable_reason": self._backchannel_unavailable_reason,
            "backchannels": [dict(event) for event in self._backchannel_events],
        }

    def start(self) -> None:
        """送信用スレッドを起動する。接続はそのスレッドで行い、その間の音声はためておく。"""
        self._sender = threading.Thread(target=self._send_loop, name="stt-stream-send", daemon=True)
        self._sender.start()

    def feed(self, pcm: bytes, *, live: bool = True) -> None:
        """録音した PCM16 モノラルを送信待ちに積む。

        live=False は、発話の開始より前の音声（ウェイクワードの前後を含む先読み分）を表す。
        その位置で届いた相槌は鳴らさない。
        """
        if not pcm or self._ended or self._closed:
            return
        if live and self._live_from_ms is None:
            self._live_from_ms = self._fed_ms
        self._fed_ms += (len(pcm) // 2) * 1000.0 / self._sample_rate
        self._queue.put(pcm)

    def feed_packet(self, packet: bytes, duration_ms: float) -> None:
        """端末が作った Opus の生パケットを、作り直さずに送信待ちに積む。

        端末は押している間の音だけを送るため、すべて発話の音声（live）として扱う。
        """
        if not packet or self._ended or self._closed:
            return
        if self._live_from_ms is None:
            self._live_from_ms = self._fed_ms
        self._fed_ms += duration_ms
        self._queue.put(OpusPacket(packet))

    def finish(self, timeout: float = TRANSCRIPT_TIMEOUT_SECONDS) -> str:
        """発話の終わりを送り、文字起こし結果を返す。得られなければ SttStreamError を送出する。"""
        self._end()
        log.info(
            "発話の送信を終えました: 音声=%.1f秒 届いた相槌=%d回",
            self._fed_ms / 1000,
            len(self._backchannel_events),
        )
        if not self._transcript_ready.wait(timeout):
            self.close()
            raise SttStreamError(f"文字起こし結果が{timeout:.0f}秒以内に届きませんでした")
        if self._transcript is None:
            self.close()
            raise SttStreamError(str(self._error or "文字起こし結果を受け取れませんでした"))
        if not self._transcript:
            # 空の文字起こしには ack が来ないため、ここで閉じる。
            self.close()
        return self._transcript

    def wait_ack(self, timeout: float) -> str | None:
        """最初の返事（ack）を待って返す。時間内に来なければ None を返す。いずれの場合も接続を閉じる。"""
        try:
            if self._transcript is None or not self._transcript:
                return None
            if not self._ack_ready.wait(max(0.0, timeout)):
                log.info("stt-gateway の最初の返事が%.1f秒以内に届きませんでした", timeout)
                return None
            # 書き出しはモデルに作らせず、ここで付ける（ARGOS_ACK_OPTIONS の説明を参照）。
            return self._openers.add_opener(self._ack) if self._ack else None
        finally:
            self.close()

    def close(self) -> None:
        """接続を閉じ、送信と受信のスレッドを終わらせる。何度呼んでもよい。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            ws = self._ws
        self._queue.put(_END)
        self._transcript_ready.set()
        self._ack_ready.set()
        if ws is not None:
            try:
                ws.close()
            except Exception:
                log.debug("stt-gateway の接続を閉じられませんでした", exc_info=True)

    def _end(self) -> None:
        """発話の終わりを送信待ちに積む。"""
        if self._ended:
            return
        self._ended = True
        self._queue.put(_END)

    def _fail(self, exc: Exception) -> None:
        """失敗を記録し、結果を待っている呼び出し側を起こす。"""
        if self._error is None:
            self._error = exc
        self._transcript_ready.set()
        self._ack_ready.set()

    def _open_connection(self) -> StreamConnection:
        """WebSocket で接続する。"""
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        if self._connect is not None:
            return self._connect(self._url, additional_headers=headers, open_timeout=CONNECT_TIMEOUT_SECONDS)
        from websockets.sync.client import connect

        return connect(self._url, additional_headers=headers, open_timeout=CONNECT_TIMEOUT_SECONDS)

    def _send_loop(self) -> None:
        """接続して start を送り、ためた音声を Opus にして送り、最後に end を送る。"""
        ws = self._connect_for_sending()
        if ws is None:
            return
        try:
            self._send_stream(ws)
        except Exception as exc:
            if not self._closed:
                log.warning("stt-gateway /stream への送信に失敗しました: url=%s error=%s", self._url, exc)
                self._fail(SttStreamError(f"stt-gateway /stream への送信に失敗しました: {exc}"))
                self.close()

    def _connect_for_sending(self) -> StreamConnection | None:
        """接続を開いて覚える。つながらない、または接続中に閉じられたら None を返す。"""
        try:
            ws = self._open_connection()
        except Exception as exc:
            log.warning("stt-gateway /stream に接続できません: url=%s error=%s", self._url, exc)
            self._fail(SttStreamError(f"stt-gateway /stream に接続できません: {exc}"))
            return None
        with self._lock:
            if self._closed:
                ws.close()
                return None
            self._ws = ws
        return ws

    def _send_stream(self, ws: StreamConnection) -> None:
        """start を送って受信を始め、ためた音声を送り切ってから end を送る。"""
        encoder = self._encoder_factory(self._sample_rate, self._bitrate)
        start = {"type": "start", "encoding": "opus", "language": self._language, **self._start_options}
        ws.send(json.dumps(start, ensure_ascii=False))
        threading.Thread(target=self._receive_loop, args=(ws,), name="stt-stream-recv", daemon=True).start()
        while (item := self._queue.get()) is not _END:
            for packet in packets_for(item, encoder):
                ws.send(packet)
        if self._closed:
            return
        for packet in encoder.flush():
            ws.send(packet)
        ws.send(json.dumps({"type": "end"}))

    def _receive_loop(self, ws: StreamConnection) -> None:
        """サーバからのイベントを受け取り、種類ごとに処理する。"""
        try:
            for message in ws:
                if isinstance(message, bytes):
                    continue
                try:
                    event = json.loads(message)
                except ValueError:
                    log.warning("stt-gateway から読めないイベントを受け取りました: %s", message[:200])
                    continue
                if isinstance(event, dict):
                    self._handle_event(event)
        except Exception as exc:
            if not self._closed:
                log.warning("stt-gateway /stream の受信が切れました: %s", exc)
        finally:
            if not self._transcript_ready.is_set():
                self._fail(SttStreamError("文字起こし結果を受け取る前に接続が切れました"))
            self._ack_ready.set()

    def _handle_event(self, event: JsonObject) -> None:
        """1 つのイベントを処理する。"""
        kind = event.get("type")
        if kind == "started":
            self._started = True
            self._backchannel_available = bool(event.get("backchannel"))
            self._backchannel_unavailable_reason = to_optional_text(event.get("backchannel_unavailable_reason"))
            if not self._backchannel_available:
                log.info("この発話では相槌を使えません: %s", self._backchannel_unavailable_reason)
        elif kind == "backchannel":
            self._handle_backchannel(event)
        elif kind == "transcript":
            self._transcript = str(event.get("text", "")).strip()
            log.info("ストリーミング文字起こし: %s (latency=%sms)", self._transcript, event.get("latency_ms"))
            self._transcript_ready.set()
            if not self._transcript:
                self._ack_ready.set()
        elif kind == "ack":
            self._ack = str(event.get("text", "")).strip()
            log.info("stt-gateway の最初の返事: %s (source=%s)", self._ack, event.get("source"))
            self._ack_ready.set()
        elif kind == "error":
            code = str(event.get("code", ""))
            detail = str(event.get("detail", ""))
            log.warning("stt-gateway /stream がエラーを返しました: %s %s", code, detail)
            # started より前の invalid_message は start が受け付けられなかったことを表す。
            # その発話は始まらず transcript も来ないため、時間切れを待たずに失敗にする。
            if code in FATAL_ERROR_CODES or (code == "invalid_message" and not self._started):
                self._fail(SttStreamError(f"stt-gateway /stream エラー {code}: {detail}"))

    def _handle_backchannel(self, event: JsonObject) -> None:
        """相槌のイベントを、録音中で、発話の開始より後の位置なら呼び出し先へ渡す。

        調査のため、届いた相槌はすべて、位置・確率・遅れ・渡したかどうかを記録してログに出す。
        遅れ（lag_ms）は、届いた時点で送り終えていた音声の長さから、相槌の位置を引いたもの。
        録音は実時間で送るため、話した時点から相槌が届くまでの時間の目安になる。
        """
        text = str(event.get("text", "")).strip()
        offset_ms = to_float(event.get("offset_ms"))
        probability = event.get("probability")
        lag_ms = self._fed_ms - offset_ms
        if not text:
            result = "empty"
        elif self._ended:
            result = "after_end"
        elif self._live_from_ms is None or offset_ms < self._live_from_ms:
            result = "pre_roll"
        elif offset_ms < self._live_from_ms + self._backchannel_start_delay_ms:
            result = "too_early"
        elif self._on_backchannel is None:
            result = "no_handler"
        else:
            result = "delivered"
        self._backchannel_events.append(
            {
                "text": text,
                "offset_ms": round(offset_ms),
                "probability": probability,
                "lag_ms": round(lag_ms),
                "result": result,
            }
        )
        log.info(
            "相槌を受信: %s 位置=%.0fms 確率=%s 遅れ=%.0fms 結果=%s",
            text,
            offset_ms,
            probability,
            lag_ms,
            result,
        )
        if result != "delivered" or self._on_backchannel is None:
            return
        try:
            self._on_backchannel(text, round(offset_ms))
        except Exception:
            log.exception("相槌の処理に失敗しました")


class SttStreamClient:
    """発話ごとに SttStreamUtterance を作る。"""

    def __init__(self, endpoint: StreamEndpoint, opus_bitrate: str = "24k", options: StreamOptions | None = None) -> None:
        """stt-gateway の接続先（url はベース URL）、Opus のビットレート、start に付ける指定を保持する。"""
        self._endpoint = replace(endpoint, url=stream_url(endpoint.url))
        self._bitrate = parse_bitrate(opus_bitrate)
        self._options = options
        # 直前と同じ書き出しを続けないよう、発話をまたいで1つの選び手を使う。
        self._openers = AckOpenerPicker()

    def open(self, sample_rate: int, on_backchannel: Callable[[str, int], object] | None = None) -> SttStreamUtterance:
        """新しい発話の送受信を始める。"""
        utterance = SttStreamUtterance(
            endpoint=self._endpoint,
            audio=StreamAudio(sample_rate, self._bitrate),
            options=self._options,
            on_backchannel=on_backchannel,
            openers=self._openers,
        )
        utterance.start()
        return utterance
