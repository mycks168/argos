#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""agyの`/usage`を実行し、モデルグループ別の使用率・リセット時刻をJSONで出力する。"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from typing import Any

from session_cleanup import list_entries, remove_history_lines, remove_new_entries
from tmux_util import cleanup, send_keys, tmux, wait_for

_LIMIT_RE = (
    r"{label}(?:\s+Remaining)?\s*\n\s*\[[^\]]*\]\s*(?P<pct>[\d.]+)%\s*\n\s*"
    r"(?:"
    r"Quota available"
    r"|(?:(?:\d+)%\s+remaining\s*(?:·\s*)?)?"
    r"(?:Refreshes\s+in\s*(?:(?P<days>\d+)d)?\s*(?:(?P<hours>\d+)h)?\s*(?:(?P<minutes>\d+)m)?)?"
    r")"
)


def _parse_limit(block: str, label: str, now: datetime) -> dict[str, Any]:
    """1つのグループ内の1つの上限(Weekly/Five Hour)を解析する。"""
    pattern = re.compile(_LIMIT_RE.format(label=re.escape(label)))
    m = pattern.search(block)
    if not m:
        raise ValueError(f"{label}を解析できませんでした:\n{block}")

    bar_pct = float(m.group("pct"))
    usage_pct = round(100 - bar_pct, 2)

    days_str, hours_str, minutes_str = (
        m.group("days"),
        m.group("hours"),
        m.group("minutes"),
    )
    if days_str is None and hours_str is None and minutes_str is None:
        reset = None
    else:
        delta = timedelta(
            days=int(days_str or 0),
            hours=int(hours_str or 0),
            minutes=int(minutes_str or 0),
        )
        reset = (now + delta).strftime("%m/%d %H:%M")

    return {"usage_pct": usage_pct, "reset": reset}


def parse_usage(screen: str, now: datetime | None = None) -> dict[str, Any]:
    """`/usage`の画面テキストからグループ別の使用率・リセット時刻を抽出する。"""
    now = now or datetime.now()

    if "CLAUDE AND GPT MODELS" not in screen:
        raise ValueError(f"/usageの出力を解析できませんでした:\n{screen}")
    split_idx = screen.index("CLAUDE AND GPT MODELS")
    gemini_block, claude_block = screen[:split_idx], screen[split_idx:]

    return {
        "gemini": {
            "weekly": _parse_limit(gemini_block, "Weekly Limit", now),
            "five_hour": _parse_limit(gemini_block, "Five Hour Limit", now),
        },
        "claude_gpt": {
            "weekly": _parse_limit(claude_block, "Weekly Limit", now),
            "five_hour": _parse_limit(claude_block, "Five Hour Limit", now),
        },
    }


def _needs_trust_confirmation(screen: str) -> bool:
    """初回起動時の信頼確認や権限確認らしい画面かを判定する。"""
    lowered = screen.lower()
    return any(
        word in lowered
        for word in (
            "do you trust",
            "trust this",
            "trust the",
            "approve",
            "permission",
            "continue?",
            "continue",
        )
    )


def _wait_until_ready(session: str) -> str:
    """agy起動後、必要なら信頼確認を通して入力可能になるまで待つ。"""
    screen = wait_for(session, lambda t: "for shortcuts" in t or _needs_trust_confirmation(t), timeout=60)
    if _needs_trust_confirmation(screen):
        time.sleep(1.0)
        send_keys(session, "Enter")
        screen = wait_for(session, lambda t: "for shortcuts" in t, timeout=60)
    return screen


# agyが記録を残す場所。調べるたびにログが1つ、履歴に /usage と /exit が増える。
AGY_DATA_DIR = Path.home() / ".gemini" / "antigravity-cli"
USAGE_COMMANDS = {"/usage", "/exit"}


def main() -> None:
    """tmuxセッション上でagyを起動して/usageを実行し、結果をJSONで標準出力する。"""
    session = f"agy_usage_{os.getpid()}"
    # 今回の実行でできた記録だけを、終わったあとで片付けられるよう、起動前の状態を覚えておく
    log_dir = AGY_DATA_DIR / "log"
    logs_before = list_entries(log_dir)
    start_ms = int(time.time() * 1000)
    tmux("new-session", "-d", "-s", session, "-x", "220", "-y", "50", "agy")
    try:
        _wait_until_ready(session)

        send_keys(session, "/usage", "Enter")
        screen = wait_for(
            session, lambda t: "CLAUDE AND GPT MODELS" in t and "Five Hour Limit" in t
        )

        result = parse_usage(screen)
    finally:
        cleanup(session)
        remove_new_entries(log_dir, logs_before)
        remove_history_lines(
            AGY_DATA_DIR / "history.jsonl",
            workspace=os.getcwd(),
            commands=USAGE_COMMANDS,
            start_ms=start_ms,
            end_ms=int(time.time() * 1000),
        )

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"エラー: {e}", file=sys.stderr)
        sys.exit(1)
