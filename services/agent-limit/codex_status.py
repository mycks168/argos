#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""codexの`/status`を実行し、使用率・リセット時刻をJSONで出力する。"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from typing import TypedDict

from tmux_util import cleanup, send_keys, tmux, wait_for


class LimitData(TypedDict):
    """利用枠の使用率とリセット時刻。"""

    usage_pct: int
    reset: str


class StatusData(TypedDict):
    """Codexの必須利用枠。"""

    five_hour: LimitData
    weekly: LimitData


class StatusDataWithCredits(StatusData, total=False):
    """任意のクレジット残高を含むCodex利用枠。"""

    credits: int


def parse_limit_row(
    pattern_label: str, screen: str, now: datetime
) -> LimitData | None:
    """5h limit または Weekly limit の行を解析する。"""
    pattern = re.compile(
        re.escape(pattern_label) +
        r":\s*\[[^\]]*\]\s*(\d+)% left \(resets "
        r"(?P<hour>\d{1,2}):(?P<minute>\d{2})(?:\s+(?P<period>AM|PM))?"
        r"(?: on (?P<day>\d{1,2}) (?P<month>\w{3}))?\)",
        re.IGNORECASE,
    )
    m = pattern.search(screen)
    if not m:
        return None
    left = int(m.group(1))
    hour = int(m.group("hour"))
    minute = int(m.group("minute"))
    period = m.group("period")
    if minute > 59 or (period and not 1 <= hour <= 12) or (not period and hour > 23):
        return None
    if period:
        # 正午と深夜の12時は、単純に12を足すと誤った時刻になる。
        hour = hour % 12 + (12 if period.upper() == "PM" else 0)

    if m.group("day") and m.group("month"):
        day = int(m.group("day"))
        mon = m.group("month")
        reset = datetime.strptime(f"{day} {mon} {now.year}", "%d %b %Y").replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if reset < now:
            reset = reset.replace(year=now.year + 1)
    else:
        reset = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if reset <= now:
            reset += timedelta(days=1)

    return {
        "usage_pct": 100 - left,
        "reset": reset.strftime("%m/%d %H:%M"),
    }


def parse_status(screen: str, now: datetime | None = None) -> StatusDataWithCredits:
    """`/status`の画面から使用率と、表示されていればクレジットを抽出する。"""
    now = now or datetime.now()

    five_hour = parse_limit_row("5h limit", screen, now)
    weekly = parse_limit_row("Weekly limit", screen, now)
    mc = re.search(r"Credits:\s*([\d,]+) credits", screen)
    if not weekly:
        raise ValueError(f"/statusの出力を解析できませんでした:\n{screen}")

    if not five_hour:
        five_hour = {
            "usage_pct": 0,
            "reset": "N/A",
        }

    result: StatusDataWithCredits = {
        "five_hour": five_hour,
        "weekly": weekly,
    }
    if mc:
        result["credits"] = int(mc.group(1).replace(",", ""))
    return result


def _is_status_ready(screen: str) -> bool:
    """クレジット表示に依存せず、週次枠の行が完成した時点で取得完了と判定する。"""
    if "refresh requested" in screen:
        return True
    return parse_limit_row("Weekly limit", screen, datetime.now()) is not None


def run_once() -> StatusDataWithCredits:
    """1回 tmux セッションを立ち上げて /status を取得する。"""
    session = f"codex_status_{os.getpid()}_{int(time.time())}"
    tmux("new-session", "-d", "-s", session, "-x", "220", "-y", "50", "codex --no-daemon")
    try:
        # 既存の端末幅が適用されても週間枠の時刻が折り返されないようにする。
        tmux("resize-window", "-t", session, "-x", "220")
        screen = wait_for(
            session,
            lambda t: "Do you trust" in t or "OpenAI Codex" in t or "Update available" in t,
            timeout=60
        )
        if "Update available" in screen:
            time.sleep(1.0)
            send_keys(session, "2", "Enter")
            screen = wait_for(
                session,
                lambda t: "Do you trust" in t or "OpenAI Codex" in t,
                timeout=60
            )

        if "Do you trust" in screen:
            time.sleep(1.0)  # キー入力の取りこぼしを防ぐためのウェイト
            send_keys(session, "Enter")
            screen = wait_for(session, lambda t: "OpenAI Codex" in t, timeout=60)

        time.sleep(1.0)  # プロンプトがキー入力を受け付けられるようにするためのウェイト
        send_keys(session, "/status")
        # 補完候補(ドロップダウン)が表示されるまで待ってからEnterで選択する。
        # 表示前にEnterを送ると"/status"という文字列がチャットへの指示として
        # 送信されてしまい、応答待ちでタイムアウトする。
        wait_for(session, lambda t: "show current session configuration" in t, timeout=60)
        time.sleep(1.0)  # 補完選択を確実にするためのウェイト
        send_keys(session, "Enter")
        screen = wait_for(
            session,
            _is_status_ready,
            timeout=60
        )
        if "refresh requested" in screen:
            raise RuntimeError("refresh requested")

        return parse_status(screen)
    finally:
        cleanup(session)


def main() -> None:
    """Codex利用枠を再試行付きで取得し、JSONとして出力する。"""
    last_error = None
    for _attempt in range(5):
        try:
            result = run_once()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        except Exception as error:
            last_error = error
            time.sleep(2)

    print(f"エラー: 複数回試行しましたが失敗しました。最後のエラー: {last_error}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
