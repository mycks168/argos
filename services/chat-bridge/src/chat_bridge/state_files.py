"""最後に処理した投稿の番号と、相談の記録をファイルに残す。"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, TextIO

log = logging.getLogger(__name__)

PRIVATE_FILE_MODE = 0o600
AUDIT_RETENTION_DAYS = 90
AUDIT_PREFIX = "audit-"

AuditResult = Literal["accepted", "succeeded", "failed", "refused"]


class CursorFile:
    """読み上げるチャンネルごとの、最後に処理した投稿の番号。"""

    def __init__(self, path: Path) -> None:
        """保存してある番号を読む。壊れていれば、初めて動かすときと同じに始める。"""
        self._path = path
        self._post_ids: dict[str, str] = {}
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self._post_ids = {str(channel): str(int(post_id)) for channel, post_id in saved.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as failure:
            log.warning("処理済みの番号を読めないので、今からの投稿だけを扱います（%s）: %s", path, failure)

    def get(self, channel_id: str) -> str | None:
        """最後に処理した投稿の番号を返す。まだなければ None。"""
        return self._post_ids.get(channel_id)

    def advance(self, channel_id: str, post_id: str) -> None:
        """番号を進めて保存する。途中で止まっても壊れないよう、書き終えてから置き換える。"""
        self._post_ids[channel_id] = post_id
        temporary = self._path.with_suffix(".tmp")
        with _open_private(temporary, os.O_TRUNC) as file:
            file.write(json.dumps(self._post_ids))
        temporary.replace(self._path)


@dataclass(frozen=True)
class AuditRecord:
    """相談1件の記録。答えの本文は、会話の履歴に残るので書かない。"""

    bot: str
    member: str
    account_id: str
    channel_id: str
    post_id: str
    text: str
    result: AuditResult


class AuditLog:
    """誰が、いつ、何を頼んだかを、日ごとのファイルに残す。"""

    def __init__(self, directory: Path) -> None:
        """記録を置くフォルダを受け取る。"""
        self._directory = directory

    def write(self, record: AuditRecord) -> None:
        """1件を書き足す。"""
        now = datetime.now().astimezone()
        line = json.dumps({"at": now.isoformat(timespec="seconds"), **asdict(record)}, ensure_ascii=False)
        with _open_private(self._directory / f"{AUDIT_PREFIX}{now:%Y%m%d}.jsonl", os.O_APPEND) as file:
            file.write(line + "\n")

    def purge(self, today: date) -> None:
        """残す日数を過ぎた記録を消す。"""
        oldest = f"{AUDIT_PREFIX}{today - timedelta(days=AUDIT_RETENTION_DAYS):%Y%m%d}.jsonl"
        for path in self._directory.glob(f"{AUDIT_PREFIX}*.jsonl"):
            if path.name < oldest:
                path.unlink(missing_ok=True)


def _open_private(path: Path, flag: int) -> TextIO:
    """本人だけが読めるファイルを、書くために開く。flag で、書き足すか書き直すかを選ぶ。"""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | flag, PRIVATE_FILE_MODE)
    return os.fdopen(descriptor, "w", encoding="utf-8")
