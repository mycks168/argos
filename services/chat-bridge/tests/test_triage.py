"""投稿の分け方のテスト。番号は、1 が自分、2 が仲間、3 が同じ機械の別のボット。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import post_of

from chat_bridge.port import IncomingPost, RepliedPost
from chat_bridge.triage import Handling, TriageRule, triage

RULE = TriageRule("1", frozenset({"1", "2", "3"}), frozenset({"2"}), frozenset({"100"}))
POST = post_of()
ELSEWHERE = replace(POST, channel_id="101")
DIRECT = replace(ELSEWHERE, is_direct=True)
FROM_BOT = replace(POST, is_author_bot=True)


@pytest.mark.parametrize(
    ("post", "expected"),
    [
        pytest.param(POST, "read", id="家族のチャンネル"),
        pytest.param(ELSEWHERE, "ignore", id="ほかのチャンネル"),
        pytest.param(DIRECT, "answer", id="個人宛ての相談"),
        pytest.param(replace(ELSEWHERE, mentioned_ids=frozenset({"1"})), "answer", id="メンション"),
        pytest.param(replace(POST, mentioned_ids=frozenset({"1"})), "answer", id="家族のチャンネルでのメンション"),
        pytest.param(replace(POST, mentioned_ids=frozenset({"3"})), "ignore", id="別のボットへのメンション"),
        pytest.param(replace(POST, mentioned_ids=frozenset({"200"})), "read", id="人へのメンション"),
        pytest.param(replace(POST, is_reply=True, replied=RepliedPost("1", False)), "read", id="知らせへの返事"),
        pytest.param(replace(POST, is_reply=True, replied=RepliedPost("2", False)), "read", id="仲間の知らせへの返事"),
        pytest.param(replace(POST, is_reply=True, replied=RepliedPost("1", True)), "answer", id="答えへの返事"),
        pytest.param(replace(POST, is_reply=True, replied=RepliedPost("3", True)), "ignore", id="別のボットの答えへの返事"),
        pytest.param(replace(DIRECT, is_reply=True, replied=RepliedPost("1", False)), "read", id="個人への知らせへの返事"),
        pytest.param(replace(DIRECT, is_reply=True, replied=RepliedPost("1", True)), "answer", id="個人宛ての答えへの返事"),
        pytest.param(replace(FROM_BOT, author_id="2"), "read", id="仲間の知らせ"),
        pytest.param(replace(FROM_BOT, author_id="2", is_reply=True), "ignore", id="仲間の答え"),
        pytest.param(replace(FROM_BOT, author_id="1"), "ignore", id="自分の知らせ"),
        pytest.param(replace(FROM_BOT, author_id="9", mentioned_ids=frozenset({"1"})), "ignore", id="知らないボット"),
    ],
)
def test_triage(post: IncomingPost, expected: Handling) -> None:
    """話しかけた相手と場所で、読むか、答えるか、何もしないかを決める。"""
    assert triage(post, RULE) == expected
