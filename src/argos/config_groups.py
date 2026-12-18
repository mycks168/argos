"""分野ごとにまとめた設定値。

`Settings` の横並びの項目を、分野ごとの小さなクラスとして取り出すために使う。
段階的な整理の途中なので、値の元は今も `Settings` の各項目にある。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, TypeVar

T = TypeVar("T")


def group_from_flat(group_type: type[T], source: Any, prefix: str) -> T:
    """`source` の `接頭辞＋項目名` の値を集めて、分野のクラスを作る。"""
    return group_type(**{field.name: getattr(source, prefix + field.name) for field in fields(group_type)})


@dataclass(frozen=True)
class LcdSettings:
    """ST7789 LCD の設定値。"""

    enabled: bool
    width: int
    height: int
    x_offset: int
    y_offset: int
    dc_pin: str
    cs_pin: str
    reset_pin: str
    baudrate: int
    font_path: str
    font_size: int


@dataclass(frozen=True)
class GreetingSettings:
    """起動時のあいさつの設定値。"""

    enabled: bool
    state_path: str


@dataclass(frozen=True)
class StartupSettings:
    """起動時の画面と音の設定値。"""

    splash_enabled: bool
    splash_seconds: float
    sound_enabled: bool


@dataclass(frozen=True)
class VoicevoxSettings:
    """VOICEVOX 読み上げの設定値。"""

    url: str
    speaker: int
    sample_rate: int
    speed_scale: float
    volume_scale: float
    bearer_token: str
    accept_opus: bool


@dataclass(frozen=True)
class KokoroSettings:
    """Kokoro 読み上げの設定値。"""

    voice: str
    speed: float
    repo_id: str
    sample_rate: int


@dataclass(frozen=True)
class WhisperSettings:
    """Whisper 文字起こしの設定値。"""

    model_size: str
    device: str
    compute_type: str


@dataclass(frozen=True)
class TtsSettings:
    """読み上げの分割・フィルター・キャッシュの設定値。"""

    filter_url: str
    filter_token: str
    delimiters: str
    cache_enabled: bool
    cache_max_chars: int
    cache_max_size_mb: int
    cache_dir: str


@dataclass(frozen=True)
class NoticeSettings:
    """通知の読み上げの設定値。"""

    speak_enabled: bool
    speak_max_chars: int
    speak_interval_seconds: float
    phrase_dir: str


@dataclass(frozen=True)
class AcknowledgementSettings:
    """相づち APIの設定値。"""

    url: str
    token: str
