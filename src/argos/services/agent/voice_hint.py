"""音声の会話でエージェントへ伝える補足（短く話す・本題から話す）。"""

from __future__ import annotations

# 回答を読み上げる会話で、毎回の依頼の末尾に付ける補足。
# 短く話す指示はシステム指示にもあるが、それは会話の最初の1回だけ渡すため、長い会話が要約されると
# 抜け落ちて回答が長くなる。毎回付けて、要約されても残るようにする。
VOICE_BREVITY_HINT = "回答は読み上げられるので、要点だけを短く話してください。細かい内容は画面に出してください。"

# 最初の返事（stt-gateway の ack）を読み上げたときに足す補足。
# 付けないと、本回答が「うん、〜なんだね」と同じ受け止めを繰り返し、返事が 2 回続いて不自然になる。
# 返事の言葉そのものは書かない。書くと、エージェントがその言葉の良し悪しを語り始めることがあった
# （今日の発話 7 件を Codex で比べた結果。docs/basic_design.md の「最初の返事」）。
FIRST_REPLY_AGENT_HINT = (
    "あなたの回答の前に、ARGOSがすでに短い返事をしています。"
    "回答は受け止めや相槌の言葉から始めず、本題から話してください。"
)

VOICE_HINT_PREFIX = "\n\n（音声会話の補足："

# 常駐する Claude（tmux）へ、起動時のシステム指示として渡す補足。
# tmux の画面には送った文がそのまま出るため、毎回の補足は付けずに、ここで1回だけ伝える。
# システム指示は会話が要約されても残るので、毎回付ける理由（要約で抜け落ちる）が当てはまらない。
VOICE_SYSTEM_INSTRUCTION = (
    "ARGOS から届く依頼の回答は、音声で読み上げられることが多いです。要点だけを短く話し、細かい内容は画面に出してください。"
    "ARGOS が先に短い返事をしていることがあるので、回答は受け止めや相槌の言葉から始めず、本題から話してください。"
)


def voice_prompt(text: str, *, has_first_reply: bool) -> str:
    """回答を読み上げる会話で、エージェントへ渡す依頼を作る。最初の返事を読み上げたなら、その補足も足す。"""
    hint = f"{FIRST_REPLY_AGENT_HINT}{VOICE_BREVITY_HINT}" if has_first_reply else VOICE_BREVITY_HINT
    return f"{text}{VOICE_HINT_PREFIX}{hint}）"


def without_voice_hint(prompt: str) -> str:
    """voice_prompt が末尾に付けた補足を外す。補足がなければそのまま返す。"""
    body, separator, _hint = prompt.rpartition(VOICE_HINT_PREFIX)
    return body if separator and prompt.endswith("）") else prompt
