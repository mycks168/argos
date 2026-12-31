"""届いた投稿を、読み上げるか、相談として答えるか、何もしないかに分ける。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from chat_bridge.port import IncomingPost

Handling = Literal["read", "answer", "ignore"]


@dataclass(frozen=True)
class TriageRule:
    """1つのボットが投稿を分けるときの決まり。argos_bot_ids は、自分たちと仲間のボットの番号。"""

    bot_id: str
    argos_bot_ids: frozenset[str]
    peer_ids: frozenset[str]
    read_aloud_channel_ids: frozenset[str]


def triage(post: IncomingPost, rule: TriageRule) -> Handling:
    """投稿の扱いを決める。"""
    is_read_aloud = post.channel_id in rule.read_aloud_channel_ids
    if post.is_author_bot:
        # 仲間の返信は、相談への答えなので読まない。
        return "read" if is_read_aloud and post.author_id in rule.peer_ids and not post.is_reply else "ignore"
    addressed = _addressed_ids(post) & rule.argos_bot_ids
    if addressed:
        return "answer" if rule.bot_id in addressed else "ignore"
    if post.is_direct and post.replied is None:
        return "answer"
    # 個人宛てで残るのは、ボットが送った知らせへの返事。答えへの返信は、上で相談に回っている。
    return "read" if is_read_aloud or post.is_direct else "ignore"


def _addressed_ids(post: IncomingPost) -> frozenset[str]:
    """投稿が話しかけている相手の番号を返す。ボットの答えへの返信は、メンションがなくても話の続きとみなす。"""
    if post.replied is not None and post.replied.is_reply:
        return post.mentioned_ids | {post.replied.author_id}
    return post.mentioned_ids
