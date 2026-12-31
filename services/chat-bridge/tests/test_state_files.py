"""処理した位置と相談の記録のテスト。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from chat_bridge.state_files import AuditLog, AuditRecord, CursorFile


def test_cursor_survives_restart(tmp_path: Path) -> None:
    """進めた位置を、起動し直しても覚えている。ファイルは本人だけが読める。"""
    path = tmp_path / "cursor.json"
    cursors = CursorFile(path)
    assert cursors.get("100") is None
    cursors.advance("100", "1")
    cursors.advance("100", "2")
    assert CursorFile(path).get("100") == "2"
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("text", ["{壊れた", "[]", '{"100": "x"}', '{"100": null}'])
def test_broken_cursor_starts_over(tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture) -> None:
    """壊れた記録では止まらず、初めて動かすときと同じに始める。"""
    path = tmp_path / "cursor.json"
    path.write_text(text, encoding="utf-8")
    assert CursorFile(path).get("100") is None
    assert "今からの投稿だけ" in caplog.text


def test_audit_is_appended_privately(tmp_path: Path) -> None:
    """誰が何を頼んだかを、本人だけが読めるファイルに書き足す。"""
    audit = AuditLog(tmp_path)
    record = AuditRecord("home", "花子", "200", "100", "500", "天気は？", "accepted")
    audit.write(record)
    audit.write(record)
    path = tmp_path / f"audit-{datetime.now():%Y%m%d}.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert (lines[0]["member"], lines[0]["text"], lines[0]["result"]) == ("花子", "天気は？", "accepted")
    assert datetime.fromisoformat(lines[0]["at"]).tzinfo is not None
    assert path.stat().st_mode & 0o777 == 0o600


def test_audit_older_than_90_days_is_removed(tmp_path: Path) -> None:
    """90日より前の記録だけを消し、ほかのファイルには触れない。"""
    today = date(2026, 12, 31)
    kept = f"audit-{today - timedelta(days=90):%Y%m%d}.jsonl"
    for name in (kept, f"audit-{today - timedelta(days=91):%Y%m%d}.jsonl", "cursor.json"):
        (tmp_path / name).touch()
    AuditLog(tmp_path).purge(today)
    assert sorted(path.name for path in tmp_path.iterdir()) == [kept, "cursor.json"]
