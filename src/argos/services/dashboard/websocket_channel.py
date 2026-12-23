"""ダッシュボードの HTTP サーバー（http.server）の 1 本の接続を、WebSocket に切り替えて使う。

別のポートやサーバーを立てず、Tailscale Serve と Bearer 認証をそのまま使うため、`Upgrade: websocket` の
要求だけをこの接続の上で切り替える。WebSocket のフレームの読み書きは websockets の sans-I/O に任せる。
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterable
from io import BufferedIOBase

from websockets.frames import Frame, Opcode
from websockets.http11 import Request
from websockets.protocol import State
from websockets.server import ServerProtocol
import contextlib

# 1 回の読み取りの上限。Opus の 20ms のパケットは 100 バイトほどなので、十分に大きい。
RECEIVE_CHUNK_BYTES = 65536
# 1 つのメッセージの上限。端末の返事の音声（Base64 の WAV）を受けることはないため、小さめにする。
MAX_MESSAGE_BYTES = 256 * 1024
SWITCHING_PROTOCOLS = 101
NORMAL_CLOSURE = 1000


class WebSocketClosedError(Exception):
    """相手が閉じた・接続が切れたときに送出する。"""


class ServerWebSocket:
    """切り替え済みの WebSocket。送信は複数のスレッドから呼んでよい。受信は 1 つのスレッドから呼ぶ。"""

    def __init__(self, reader: BufferedIOBase, connection: socket.socket, protocol: ServerProtocol) -> None:
        """HTTP サーバーの読み取り口（読み残しを含む）・ソケット・プロトコルの状態を保持する。"""
        self._reader = reader
        self._connection = connection
        self._protocol = protocol
        self._lock = threading.Lock()
        self._fragments: list[Frame] = []
        self._pending: list[str | bytes] = []

    @classmethod
    def accept(
        cls, reader: BufferedIOBase, connection: socket.socket, path: str, headers: Iterable[tuple[str, str]]
    ) -> ServerWebSocket | None:
        """HTTP の要求を WebSocket に切り替える。要求が不正なら、エラーの応答を返して None を返す。

        reader は http.server の rfile。要求の直後に届いた分がそこに読み込まれている場合があるため、
        ソケットを直接読まず、rfile から読む。
        """
        protocol = ServerProtocol(max_size=MAX_MESSAGE_BYTES)
        # http.server が読んだ要求を組み立て直して渡す。プロトコルは要求を読んでからフレームを読む作りのため。
        request_lines = [f"GET {path} HTTP/1.1", *(f"{name}: {value}" for name, value in headers), "", ""]
        protocol.receive_data("\r\n".join(request_lines).encode("latin-1"))
        request = next((event for event in protocol.events_received() if isinstance(event, Request)), None)
        if request is None:
            return None
        response = protocol.accept(request)
        protocol.send_response(response)
        channel = cls(reader, connection, protocol)
        channel._flush()
        if response.status_code != SWITCHING_PROTOCOLS:
            return None
        return channel

    def receive(self, timeout_seconds: float) -> str | bytes:
        """次のメッセージを返す。テキストは str、バイナリは bytes。

        timeout_seconds の間なにも届かなければ TimeoutError、閉じられたら WebSocketClosedError を送出する。
        """
        while not self._pending:
            self._read_frames(timeout_seconds)
        return self._pending.pop(0)

    def send_json(self, payload: dict[str, object]) -> None:
        """JSON をテキストのメッセージで送る。閉じていれば WebSocketClosedError を送出する。"""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with self._lock:
            if self._protocol.state is not State.OPEN:
                raise WebSocketClosedError("WebSocket は閉じています")
            self._protocol.send_text(data)
            self._flush_locked()

    def close(self) -> None:
        """正常に閉じる。すでに閉じていても呼んでよい。"""
        with self._lock:
            if self._protocol.state is State.OPEN:
                self._protocol.send_close(NORMAL_CLOSURE)
                with contextlib.suppress(OSError):
                    self._flush_locked()

    def _read_frames(self, timeout_seconds: float) -> None:
        """ソケットから読み、届いたフレームをメッセージにまとめる。"""
        self._connection.settimeout(timeout_seconds)
        try:
            data = self._reader.read1(RECEIVE_CHUNK_BYTES)
        except TimeoutError as exc:
            raise TimeoutError(f"{timeout_seconds:.0f}秒のあいだ何も届きませんでした") from exc
        except OSError as exc:
            raise WebSocketClosedError(f"接続が切れました: {exc}") from exc
        with self._lock:
            if data:
                self._protocol.receive_data(data)
            else:
                self._protocol.receive_eof()
            frames = self._protocol.events_received()
            # ping への pong や close への応答を返す。
            self._flush_locked()
        for frame in frames:
            if isinstance(frame, Frame):
                self._collect(frame)
        is_closed = not data or self._protocol.state in (State.CLOSING, State.CLOSED)
        if is_closed and not self._pending:
            raise WebSocketClosedError("相手が接続を閉じました")

    def _collect(self, frame: Frame) -> None:
        """データのフレームを、分割されていればつなげてメッセージにする。"""
        if frame.opcode not in (Opcode.TEXT, Opcode.BINARY, Opcode.CONT):
            return
        self._fragments.append(frame)
        if not frame.fin:
            return
        first, payload = self._fragments[0], b"".join(part.data for part in self._fragments)
        self._fragments = []
        self._pending.append(payload.decode("utf-8") if first.opcode is Opcode.TEXT else payload)

    def _flush(self) -> None:
        """送信待ちのデータを書き出す。"""
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        """送信待ちのデータを書き出す（ロックを持った状態で呼ぶ）。"""
        for chunk in self._protocol.data_to_send():
            if chunk:
                self._connection.sendall(chunk)
