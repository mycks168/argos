"""しきい値を調べるための、ウェイクワードのスコアの記録。"""

from __future__ import annotations

import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)


def append_score_log(path: Path, score: float, threshold: float, *, detected: bool) -> None:
    """スコアを1行追記する。書けなくても待ち受けは止めない。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        line = f"{timestamp} score={score:.4f} threshold={threshold:.4f} detected={int(detected)}\n"
        with path.open("a", encoding="utf-8") as file:
            file.write(line)
    except OSError:
        log.debug("ウェイクワードスコアログを書き込めませんでした: %s", path, exc_info=True)
