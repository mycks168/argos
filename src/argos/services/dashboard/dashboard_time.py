"""ダッシュボードの表示状態に付ける時刻。"""

from __future__ import annotations

from datetime import datetime


def now_iso() -> str:
    """現在時刻を、秒までの ISO 8601 形式（時差付き）で返す。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")
