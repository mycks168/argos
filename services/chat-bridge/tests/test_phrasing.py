"""声と画面に出す文の整え方のテスト。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import post_of

from chat_bridge.phrasing import consultation_text, reply_chunks, screen_text, spoken_text
from chat_bridge.port import AttachmentKind


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("迎えに来て", "迎えに来て"),
        ("これ見て https://example.com/a?b=1 ね", "これ見て リンク ね"),
        ("着いた。\n\n駅にいる", "着いた。駅にいる"),
        ("了解<:ok:123>", "了解"),
        ("あ" * 200, "あ" * 200),
        ("あ" * 201, "あ" * 200 + "。続きはチャットを見てね"),
    ],
)
def test_text_is_shaped_for_speech(text: str, spoken: str) -> None:
    """リンクや改行を聞きやすくし、長い文は途中で切る。"""
    assert spoken_text(post_of(text)) == spoken


@pytest.mark.parametrize(
    ("attachments", "expected"),
    [(("image", "file"), "写真が届いたよ"), (("file",), "ファイルが届いたよ"), (("sticker",), "スタンプが届いたよ"), ((), "")],
)
def test_attachment_only_post_is_described(attachments: tuple[AttachmentKind, ...], expected: str) -> None:
    """本文がなければ、添付の種類で言い表す。"""
    post = replace(post_of(""), attachments=attachments)
    assert (spoken_text(post), screen_text(post)) == (expected, expected)


def test_screen_keeps_original_text() -> None:
    """画面には、リンクも含めて元の文を出す。"""
    assert screen_text(post_of("https://example.com")) == "https://example.com"


def test_consultation_tells_who_and_what_is_missing() -> None:
    """相談には、話している人の名前と、受け取れない添付があることを書く。"""
    post = replace(post_of("明日の天気は？"), attachments=("image",))
    assert consultation_text("花子", post).splitlines() == [
        "（チャットでの花子からの相談）",
        "明日の天気は？",
        "（添付があるが、ARGOS は中身を受け取れない）",
    ]


def test_long_reply_is_split_without_losing_text() -> None:
    """長い返信は、行の切れ目か上限の長さで分ける。"""
    assert reply_chunks("短い") == ["短い"]
    assert reply_chunks(" ") == []
    assert reply_chunks("あ" * 1500 + "\n" + "い" * 1500) == ["あ" * 1500, "い" * 1500]
    assert [len(chunk) for chunk in reply_chunks("あ" * 4500)] == [2000, 2000, 500]
