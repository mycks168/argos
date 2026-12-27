"""音声の会話でエージェントへ伝える補足のテスト。"""

from argos.services.agent.voice_hint import (
    FIRST_REPLY_AGENT_HINT,
    VOICE_BREVITY_HINT,
    voice_prompt,
    without_voice_hint,
)


def test_voice_prompt_adds_first_reply_hint_only_when_replied():
    """最初の返事を読み上げたときだけ、本題から話す補足を足す。"""
    assert voice_prompt("質問", has_first_reply=False) == f"質問\n\n（音声会話の補足：{VOICE_BREVITY_HINT}）"
    assert voice_prompt("質問", has_first_reply=True) == f"質問\n\n（音声会話の補足：{FIRST_REPLY_AGENT_HINT}{VOICE_BREVITY_HINT}）"


def test_without_voice_hint_removes_only_added_hint():
    """付けた補足だけを外し、補足のない依頼や途中に同じ言葉がある依頼はそのまま返す。"""
    for has_first_reply in (False, True):
        assert without_voice_hint(voice_prompt("質問\n\n続き", has_first_reply=has_first_reply)) == "質問\n\n続き"
    assert without_voice_hint("質問") == "質問"
    assert without_voice_hint("前\n\n（音声会話の補足：途中） 後") == "前\n\n（音声会話の補足：途中） 後"
