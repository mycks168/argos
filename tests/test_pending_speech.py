"""読み上げ待ちの応答の置き場のテスト。"""

from argos.core.pending_speech import PendingSlotSpeech


def test_put_append_peek_and_take():
    """置き換え・つなぎ足し・のぞき見・取り出しができ、取り出すと空になる。"""
    pending = PendingSlotSpeech()
    assert pending.is_empty()
    pending.append("a", "一")
    pending.append("a", "二")
    assert pending.peek("a") == "一\n二"
    pending.put("a", "三")
    assert pending.take("a") == "三"
    assert pending.take("a") == ""
    assert pending.is_empty()
