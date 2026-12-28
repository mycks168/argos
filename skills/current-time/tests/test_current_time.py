"""今の時刻を答えるスクリプトのテスト。"""

from __future__ import annotations

import datetime

import current_time


def test_describe_reads_date_weekday_and_time():
    """日付・曜日・時刻を、0を付けずに並べる。"""
    assert current_time.describe(datetime.datetime(2026, 12, 29, 15, 4)) == "12月29日火曜日、15時4分だよ。"


def test_main_prints_one_line(capsys):
    """今の時刻を1行だけ出す。"""
    current_time.main()
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].endswith("分だよ。")
