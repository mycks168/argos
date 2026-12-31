"""投稿を、声と画面に出す文に整える純粋な関数。"""

from __future__ import annotations

import re

from chat_bridge.port import AttachmentKind, IncomingPost

SPOKEN_MAX_LENGTH = 200
SCREEN_MAX_LENGTH = 2000
CONTINUED = "。続きはチャットを見てね"
# チャットが1回に受け付ける文字数。
REPLY_MAX_LENGTH = 2000

URL_PATTERN = re.compile(r"https?://\S+")
CUSTOM_EMOJI_PATTERN = re.compile(r"<a?:\w+:\d+>")
LINE_BREAK_PATTERN = re.compile(r"[。、\s]*\n\s*")
ATTACHMENT_PHRASES: dict[AttachmentKind, str] = {
    "image": "写真が届いたよ",
    "file": "ファイルが届いたよ",
    "sticker": "スタンプが届いたよ",
}


def spoken_text(post: IncomingPost) -> str:
    """声で読む文にする。読むものがなければ空文字。"""
    text = URL_PATTERN.sub("リンク", CUSTOM_EMOJI_PATTERN.sub("", post.text)).strip()
    text = LINE_BREAK_PATTERN.sub("。", text)
    if len(text) > SPOKEN_MAX_LENGTH:
        return text[:SPOKEN_MAX_LENGTH] + CONTINUED
    return text or _attachment_text(post)


def screen_text(post: IncomingPost) -> str:
    """画面だけに出す文にする。出すものがなければ空文字。"""
    return post.text.strip()[:SCREEN_MAX_LENGTH] or _attachment_text(post)


def _attachment_text(post: IncomingPost) -> str:
    """本文のない投稿を、添付の種類で言い表す。"""
    return ATTACHMENT_PHRASES[post.attachments[0]] if post.attachments else ""


def consultation_text(member_name: str, post: IncomingPost) -> str:
    """エージェントへ渡す相談の文にする。伝言を頼まれたときに書けるよう、話している人の名前を付ける。"""
    lines = [f"（チャットでの{member_name}からの相談）", post.text.strip()]
    if post.attachments:
        lines.append("（添付があるが、ARGOS は中身を受け取れない）")
    return "\n".join(line for line in lines if line)


def reply_chunks(text: str) -> list[str]:
    """返信を、チャットが受け付ける長さに分ける。できるだけ行の切れ目で分ける。"""
    chunks: list[str] = []
    rest = text.strip()
    while len(rest) > REPLY_MAX_LENGTH:
        line_end = rest.rfind("\n", 1, REPLY_MAX_LENGTH)
        cut = line_end if line_end > 0 else REPLY_MAX_LENGTH
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    return [*chunks, rest] if rest else chunks
