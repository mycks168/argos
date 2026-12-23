"""ollama への問い合わせ先の型。振り分けと通知の要約が同じ形で使う。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OllamaEndpoint:
    """ollama の接続先・モデルと、問い合わせの待ち時間・モデルを置いておく時間。"""

    url: str
    model: str
    timeout_seconds: float
    keep_alive: str = "30m"
