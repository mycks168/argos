"""今の時刻と日付を、読み上げやすい1行で出す。"""

from __future__ import annotations

import datetime

WEEKDAYS = "月火水木金土日"


def describe(now: datetime.datetime) -> str:
    """日付・曜日・時刻を、読み上げる文にする。"""
    return f"{now.month}月{now.day}日{WEEKDAYS[now.weekday()]}曜日、{now.hour}時{now.minute}分だよ。"


def main() -> None:
    """今の時刻を出力する。"""
    print(describe(datetime.datetime.now()))


if __name__ == "__main__":
    main()
