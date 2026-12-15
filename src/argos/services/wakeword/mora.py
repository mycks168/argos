"""ひらがなの文字列を音の単位（モーラ）に分け、各モーラの母音を取り出す。

呼びかけの名前に依存しないよう、かなと母音の対応表は持たず、Unicodeの文字名
（「HIRAGANA LETTER GA」の末尾の「GA」）から母音を読み取る。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

HIRAGANA_FIRST = "ぁ"
HIRAGANA_LAST = "ゖ"
VOWEL_LETTERS = "aeiou"
SMALL_PREFIX = "SMALL"
# 「っ」「ん」は母音を持たない。母音の代わりにこの印で表し、同じ印どうしだけを一致とみなす
GEMINATE_MARK = "Q"
MORAIC_NASAL_MARK = "N"
SMALL_TSU_NAME = "TU"
MORAIC_NASAL_NAME = "N"


@dataclass(frozen=True)
class Mora:
    """モーラ1つ。text は元のかな（「じゃ」なら2文字）、vowel は母音か「っ」「ん」の印。start は元の位置。"""

    text: str
    vowel: str
    start: int


def split_moras(text: str) -> list[Mora | None]:
    """ひらがなの文字列をモーラに分ける。ひらがな以外の文字の位置には None を入れる（照合の区切り）。

    小さい「ゃ」「ぁ」などは前のモーラにまとめ、母音をその小さい字の母音に置き換える（「じゃ」は a）。
    """
    moras: list[Mora | None] = []
    for index, character in enumerate(text):
        if not _is_hiragana(character):
            moras.append(None)
            continue
        letter = unicodedata.name(character).split()[-1]
        is_small = SMALL_PREFIX in unicodedata.name(character).split()
        previous = moras[-1] if moras else None
        if is_small and letter != SMALL_TSU_NAME and previous is not None:
            moras[-1] = Mora(previous.text + character, _vowel_of(letter), previous.start)
            continue
        vowel = GEMINATE_MARK if is_small and letter == SMALL_TSU_NAME else _vowel_of(letter)
        moras.append(Mora(character, vowel, index))
    return moras


def is_all_hiragana(text: str) -> bool:
    """空でなく、すべてひらがなかを返す。"""
    return bool(text) and all(_is_hiragana(character) for character in text)


def _is_hiragana(character: str) -> bool:
    """ひらがな1文字かを返す。"""
    return HIRAGANA_FIRST <= character <= HIRAGANA_LAST


def _vowel_of(letter: str) -> str:
    """文字名の末尾（「GA」「N」など）から母音を返す。「ん」は印を返す。"""
    if letter == MORAIC_NASAL_NAME:
        return MORAIC_NASAL_MARK
    last = letter[-1].lower()
    return last if last in VOWEL_LETTERS else letter
