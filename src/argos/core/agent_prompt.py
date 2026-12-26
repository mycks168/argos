"""エージェントへ渡す依頼の組み立て（最初の返事のあとの補足・ARGOS だけで済ませた会話の履歴）。"""

from __future__ import annotations

import datetime

# 最初の返事（stt-gateway の ack）を読み上げたときに、エージェントへの依頼の末尾に付ける補足。
# 付けないと、本回答が「うん、〜なんだね」と同じ受け止めを繰り返し、返事が 2 回続いて不自然になる。
# 返事の言葉そのものは書かない。書くと、エージェントがその言葉の良し悪しを語り始めることがあった
# （今日の発話 7 件を Codex で比べた結果。docs/basic_design.md の「最初の返事」）。
FIRST_REPLY_AGENT_HINT = (
    "（音声会話の補足：あなたの回答の前に、ARGOSがすでに短い返事をしています。"
    "回答は受け止めや相槌の言葉から始めず、本題から話してください。）"
)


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


def prompt_after_first_reply(text: str) -> str:
    """最初の返事を読み上げた後にエージェントへ渡す依頼を作る。"""
    return f"{text}\n\n{FIRST_REPLY_AGENT_HINT}"
