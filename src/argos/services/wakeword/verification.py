"""ウェイクワード検知後の文字起こしから、呼びかけを探して取り除く。

ウェイクワードのモデルは、テレビや会話の中の似た音にも反応する。検知した発話の
文字起こしに呼びかけがあるかを確かめ、あれば呼びかけの部分を除いてから処理する。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

from argos.services.wakeword.mora import Mora, is_all_hiragana, split_moras

WakewordVerifyMode = Literal["off", "wakeword", "intent"]
VERIFY_MODES: tuple[WakewordVerifyMode, ...] = ("off", "wakeword", "intent")
YAML_OFF_AS_BOOLEAN = "false"

# カタカナとひらがなの文字コードの差。「ア」(U+30A2) - 「あ」(U+3042)。
KATAKANA_TO_HIRAGANA_OFFSET = 0x60
KATAKANA_FIRST = "ァ"
KATAKANA_LAST = "ヶ"
# 「アルゴース」のように伸ばして聞き取られても、同じ呼びかけとみなすため照合では無視する。
LONG_VOWEL_MARK = "ー"
HALFWIDTH_SOUND_MARKS = ("ﾞ", "ﾟ")
# 呼びかけの直後に続く区切り。呼びかけと一緒に取り除く。
SEPARATOR_CHARACTERS = " \t\r\n　、。,.，．:：!！?？-‐～〜…"
# 呼びかけに近い音とみなす照合を使う、呼びかけの最短の長さ（モーラ数）。
# 短い名前では母音の並びが同じ言葉が多すぎる（「ナナ」に対する「ママ」など）ため。
MIN_NEAR_SOUND_MORAS = 4


@dataclass(frozen=True)
class WakewordLocation:
    """文字起こしの中で呼びかけがある範囲（元の文字列の位置）と、当たった別名。

    is_near_sound は、表記ではなく音が近いことで呼びかけとみなしたか（「マルボス」など）。
    """

    start: int
    end: int
    alias: str
    is_near_sound: bool = False


@dataclass(frozen=True)
class AcceptedUtterance:
    """処理へ進める発話。

    text は呼びかけを除いた本文。is_verified は呼びかけを確かめたか。
    transcript は、音が近いことで当たった箇所を別名に置き換えた文字起こしの全文
    （話しかけの判定に渡す）。is_near_sound は音が近いことで呼びかけとみなしたか。
    """

    text: str
    is_verified: bool
    transcript: str = ""
    is_near_sound: bool = False


@dataclass(frozen=True)
class RejectedUtterance:
    """破棄する発話と、その理由。"""

    reason: Literal["wakeword_missing", "wakeword_only"]


def check_wakeword_utterance(
    transcript: str, aliases: tuple[str, ...], mode: WakewordVerifyMode
) -> AcceptedUtterance | RejectedUtterance:
    """ウェイクワードで受け付けた発話の文字起こしを、確かめ方に従って判定する。"""
    is_verifying = mode != "off"
    location = find_wakeword(transcript, aliases, allow_near_sound=is_verifying)
    if is_verifying and location is None:
        return RejectedUtterance("wakeword_missing")
    is_near_sound = location is not None and location.is_near_sound
    if location is not None and is_near_sound:
        # 聞き違えた箇所を別名に直し、エージェントと話しかけの判定には正しい名前で渡す
        transcript = transcript[: location.start] + location.alias + transcript[location.end :]
        location = WakewordLocation(location.start, location.start + len(location.alias), location.alias)
    text = remove_wakeword(transcript, location, allow_inner=is_verifying)
    if not text:
        return RejectedUtterance("wakeword_only")
    return AcceptedUtterance(text, is_verifying, transcript.strip(), is_near_sound)


def parse_verify_mode(value: str) -> WakewordVerifyMode:
    """設定値を呼びかけの確かめ方に変換する。"""
    normalized = value.strip().lower()
    # config.yaml に引用符なしで `verify: off` と書くと、YAML では真偽値の false として読まれるため
    if normalized == YAML_OFF_AS_BOOLEAN:
        return "off"
    if normalized not in VERIFY_MODES:
        raise ValueError(f"wakeword.verify は {', '.join(VERIFY_MODES)} のいずれかを指定してください: {value}")
    return normalized


def find_wakeword(
    text: str, aliases: tuple[str, ...], *, allow_near_sound: bool = False
) -> WakewordLocation | None:
    """文字起こしの中で最初に現れる呼びかけの範囲を返す。無ければNoneを返す。

    全角・半角、大文字・小文字、ひらがな・カタカナの違いと伸ばす音（ー）は無視して照合する。
    表記で見つからず allow_near_sound が真なら、音が近い箇所（_find_near_sound）を探す。
    """
    folded_text, positions = _fold_with_positions(text)
    found: WakewordLocation | None = None
    for alias in aliases:
        folded_alias, _ = _fold_with_positions(alias)
        if not folded_alias:
            continue
        index = folded_text.find(folded_alias)
        if index < 0:
            continue
        location = WakewordLocation(positions[index], positions[index + len(folded_alias) - 1] + 1, alias)
        if found is None or location.start < found.start:
            found = location
    if found is None and allow_near_sound:
        found = _find_near_sound(folded_text, positions, aliases)
    return found


def _find_near_sound(folded_text: str, positions: list[int], aliases: tuple[str, ...]) -> WakewordLocation | None:
    """呼びかけと音が近い箇所を探す（「アルゴス」に対する「マルボス」など）。

    モーラの数・各モーラの母音・最後のモーラが同じなら、子音だけの聞き違いとみなす。
    1文字違いの照合と違い、「アルゴリズム」（母音が あ・う・お・い）は当たらない。
    名前に依存しないよう、条件は別名のかな表記から作る。かなにできない別名（ARGOS）と、
    MIN_NEAR_SOUND_MORAS 未満の短い別名は使わない。
    """
    text_moras = split_moras(folded_text)
    found: WakewordLocation | None = None
    for alias in aliases:
        folded_alias, _ = _fold_with_positions(alias)
        if not is_all_hiragana(folded_alias):
            continue
        alias_moras = [mora for mora in split_moras(folded_alias) if mora is not None]
        if len(alias_moras) < MIN_NEAR_SOUND_MORAS:
            continue
        for window_start in range(len(text_moras) - len(alias_moras) + 1):
            window = _near_sound_window(text_moras[window_start : window_start + len(alias_moras)], alias_moras)
            if window is None:
                continue
            first, last = window[0], window[-1]
            location = WakewordLocation(
                positions[first.start], positions[last.start + len(last.text) - 1] + 1, alias, is_near_sound=True
            )
            if found is None or location.start < found.start:
                found = location
            break
    return found


def _near_sound_window(window: list[Mora | None], alias_moras: list[Mora]) -> list[Mora] | None:
    """文字起こしのモーラの並びが、別名と母音の並び・最後のモーラで一致すればその並びを返す。"""
    window_moras = [mora for mora in window if mora is not None]
    if len(window_moras) != len(alias_moras):
        return None
    if [mora.vowel for mora in window_moras] != [mora.vowel for mora in alias_moras]:
        return None
    return window_moras if window_moras[-1].text == alias_moras[-1].text else None


def remove_wakeword(text: str, location: WakewordLocation | None, *, allow_inner: bool) -> str:
    """呼びかけと、その前に付いた言葉（「ねぇ、」など）を取り除いた本文を返す。

    allow_inner が偽なら、文の先頭にある呼びかけだけを取り除く。
    文の途中の呼びかけでも、直後に区切りが無いもの（「…アルゴスの設定」）は文の一部なので残す。
    """
    stripped = text.strip()
    if location is None:
        return stripped
    is_leading = not text[: location.start].strip()
    if not is_leading and not (allow_inner and _is_followed_by_separator(text, location.end)):
        return stripped
    return text[location.end :].lstrip(SEPARATOR_CHARACTERS).strip()


def _is_followed_by_separator(text: str, end: int) -> bool:
    """呼びかけの直後が区切りか文の終わりかを返す。"""
    return end >= len(text) or text[end] in SEPARATOR_CHARACTERS


def _fold_with_positions(text: str) -> tuple[str, list[int]]:
    """照合用にそろえた文字列と、その各文字の元の位置を返す。"""
    folded_characters: list[str] = []
    positions: list[int] = []
    index = 0
    while index < len(text):
        # 半角カナの濁点・半濁点は前の文字と合わせて正規化しないと「ゴ」にならない
        length = 2 if text[index + 1 : index + 2] in HALFWIDTH_SOUND_MARKS else 1
        for folded in _fold_character(text[index : index + length]):
            folded_characters.append(folded)
            positions.append(index)
        index += length
    return "".join(folded_characters), positions


def _fold_character(character: str) -> str:
    """1文字（半角カナは濁点込み）を照合用にそろえる（NFKC、小文字、カタカナはひらがな、伸ばす音は消す）。"""
    folded = unicodedata.normalize("NFKC", character).lower()
    return "".join(_katakana_to_hiragana(part) for part in folded if part != LONG_VOWEL_MARK)


def _katakana_to_hiragana(character: str) -> str:
    """カタカナ1文字をひらがなにする。カタカナでなければそのまま返す。"""
    if KATAKANA_FIRST <= character <= KATAKANA_LAST:
        return chr(ord(character) - KATAKANA_TO_HIRAGANA_OFFSET)
    return character
