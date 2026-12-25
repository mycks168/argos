"""stt-gateway の /stream への接続先・送る音声の形式・start の指定と、接続の形。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from argos.value_types.json_types import JsonObject

if TYPE_CHECKING:
    pass
from argos.services.stt.opus_encoding import (
    OpusPacketEncoder,
)


class StreamConnection(Protocol):
    """stt-gateway /stream との WebSocket 接続のうち、使う操作だけの形。"""

    def send(self, message: str | bytes) -> None:
        """文字列（JSON）または音声のかたまりを送る。"""

    def close(self) -> None:
        """接続を閉じる。"""

    def __iter__(self) -> Iterator[str | bytes]:
        """届いたメッセージを順に返す。"""


class StreamConnector(Protocol):
    """WebSocket で接続する関数の形。websockets の connect と同じ呼び方をする。"""

    def __call__(self, url: str, *, additional_headers: dict[str, str], open_timeout: float) -> StreamConnection:
        """接続を開いて返す。"""


class SttStreamError(RuntimeError):
    """ストリーミング文字起こしで結果を得られなかったときに送出する例外。"""


def stream_url(base_url: str) -> str:
    """stt-gateway のベース URL から /stream の WebSocket URL を作る。"""
    base = base_url.strip().rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return f"{base}/stream"


@dataclass(frozen=True)
class StreamEndpoint:
    """stt-gateway の /stream への接続（URL・Bearer トークン・言語と、接続に使う関数）。"""

    url: str
    token: str
    language: str
    connect: StreamConnector | None = None


@dataclass(frozen=True)
class StreamAudio:
    """送る音声の形式（PCM のサンプリング周波数・Opus のビットレートと符号化の方法）。"""

    sample_rate: int
    bitrate: int
    encoder_factory: Callable[[int, int], OpusPacketEncoder] = OpusPacketEncoder


@dataclass(frozen=True)
class StreamOptions:
    """start に付ける指定と、話し始めてから相槌を鳴らさない時間。

    予測モデルは話し始めの1秒ほどでも相槌を打つべきと判断することがあり、
    話し始めた直後の「うん」は割り込みに聞こえるため、backchannel_start_delay_ms の間は鳴らさない。
    """

    start_options: JsonObject | None = None
    backchannel_start_delay_ms: float = 0.0
