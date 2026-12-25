"""環境変数から真偽値・数値・一覧を読み取る、設定の読み込みで共通に使う関数。"""

from __future__ import annotations

import os
import re


def bool_env(name: str, default: bool) -> bool:
    """環境変数を真偽値として読み込む。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def env_with_fallback(name: str, fallback_name: str, default: str) -> str:
    """新しい環境変数名を優先し、なければ旧名、どちらもなければ既定値を返す。"""
    value = os.environ.get(name)
    if value is not None:
        return value
    return os.environ.get(fallback_name, default)


def bool_env_with_fallback(name: str, fallback_name: str, default: bool) -> bool:
    """真偽値の環境変数を、新名優先・旧名フォールバックで読み込む。"""
    if os.environ.get(name) is not None:
        return bool_env(name, default)
    return bool_env(fallback_name, default)


def float_env_with_fallback(name: str, fallback_name: str, default: float) -> float:
    """浮動小数の環境変数を、新名優先・旧名フォールバックで読み込む。"""
    return float(env_with_fallback(name, fallback_name, str(default)))


def split_phrases(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """セミコロン（半角・全角）・改行区切りのフレーズ一覧を環境変数から読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return default
    phrases = tuple(part.strip() for part in re.split(r"[;；\n]+", raw) if part.strip())
    return phrases or default


def split_aliases(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """カンマ（半角・全角）・改行区切りの別名一覧を環境変数から読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return default
    aliases = tuple(part.strip() for part in re.split(r"[,，、\n]+", raw) if part.strip())
    return aliases or default


def split_device_env(name: str) -> tuple[str, ...]:
    """環境変数を録音デバイス候補として読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return ()
    if ";" in raw:
        return tuple(part.strip() for part in raw.split(";") if part.strip())
    import re

    devices = re.findall(r"(?:plug)?hw:CARD=[^,\s;]+,DEV=\d+|(?:sysdefault|front|dsnoop):CARD=[^,\s;]+(?:,DEV=\d+)?", raw)
    if devices:
        return tuple(devices)
    return (raw.strip(),)


def optional_int(raw: str | None) -> int | None:
    """空文字をNoneとして扱い、値があれば整数へ変換する。"""
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())
