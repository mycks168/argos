"""エージェントへ渡す依頼に足す、ARGOS だけで済ませた会話の履歴。"""

from __future__ import annotations

import datetime


def relative_time(then: datetime.datetime, now: datetime.datetime) -> str:
    """何分前・何時間前かを、短い日本語で返す。"""
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "1分以内"
    if minutes < 60:
        return f"{minutes}分前"
    hours = minutes // 60
    return f"{hours}時間前" if hours < 48 else f"{hours // 24}日前"


def format_local_turns(turns: list[tuple[datetime.datetime, str, str]], now: datetime.datetime) -> str:
    """エージェントが知らない、ARGOSだけで済ませた会話を、時刻付きの会話履歴として書く。"""
    lines = [
        f"- {then.month}月{then.day}日 {then.hour}:{then.minute:02d}（{relative_time(then, now)}） "
        f"利用者「{user}」 ARGOS「{reply}」"
        for then, user, reply in turns
    ]
    return "（前の会話：\n" + "\n".join(lines) + "\n）\n"
