"""端末へ返すイベントの形の判定と変換（Accept の読み取り・音声の Opus への変換）。"""

from __future__ import annotations

import base64
import logging

from argos.services.audio.opus_codec import OpusCodecError, encode_wav_to_opus
from argos.services.dashboard.terminal_stream_endpoint import TurnEvent

log = logging.getLogger(__name__)

AUDIO_EVENTS = frozenset({"audio", "notice"})
# 声を鳴らすためだけのイベント。応答の本文は text と done で届くので、外しても文は欠けない。
VOICE_EVENTS = frozenset({"audio", "backchannel", "progress"})


def is_voice_event(event: TurnEvent) -> bool:
    """応答の声・相槌・進み具合の声のイベントかを判定する。"""
    return event.get("event") in VOICE_EVENTS


def accepts_event_stream(accept: str) -> bool:
    """AcceptヘッダがSSE（``text/event-stream``）を求めているか判定する。"""
    return any(part.split(";")[0].strip().lower() == "text/event-stream" for part in accept.split(","))


def accepts_text_only(accept: str) -> bool:
    """Acceptヘッダが音声を含まずテキストのみを要求しているか判定する。

    ``text/plain`` や ``text/event-stream`` などテキスト系だけが指定され、
    ``*/*`` や ``audio/*`` を含まないときに True を返す。ヘッダ未指定や ``*/*``
    を含む場合は音声も返す（False）。端末クライアントは Accept を
    指定しない（requests既定は ``*/*``）ため、音声のターンになる。
    """
    types = [part.split(";")[0].strip().lower() for part in accept.split(",") if part.strip()]
    if not types:
        return False
    if any(media == "*/*" or media.startswith("audio/") for media in types):
        return False
    return all(media.startswith("text/") for media in types)


def encode_audio_event_to_opus(event: TurnEvent) -> TurnEvent:
    """audioイベントのWAVペイロードをOgg Opusへ変換する。失敗時はWAVのまま返す。

    音声を持たないイベント（text・progress・done など）は変換せずにそのまま返す。
    変換するたびにffmpegを起動するため、音声のないイベントを渡すと失敗のうえ時間もかかる。
    """
    if event.get("event") not in AUDIO_EVENTS or event.get("format") != "wav":
        return event
    try:
        wav = base64.b64decode(str(event.get("data", "")))
        opus = encode_wav_to_opus(wav)
    except (OpusCodecError, ValueError):
        log.exception("応答音声のOpusエンコードに失敗したためWAVのまま返します")
        return event
    converted = dict(event)
    converted["format"] = "opus"
    converted["data"] = base64.b64encode(opus).decode("ascii")
    return converted
