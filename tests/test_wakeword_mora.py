from argos.services.wakeword.mora import (
    GEMINATE_MARK,
    MORAIC_NASAL_MARK,
    Mora,
    is_all_hiragana,
    split_moras,
)


def test_split_moras_reads_vowels_from_character_names():
    """母音はかなの文字名から読み、小さい字は前の音にまとめる。"""
    assert split_moras("じゃあるごす") == [
        Mora("じゃ", "a", 0),
        Mora("あ", "a", 2),
        Mora("る", "u", 3),
        Mora("ご", "o", 4),
        Mora("す", "u", 5),
    ]


def test_split_moras_marks_geminate_nasal_and_non_kana():
    """「っ」「ん」は印で表し、ひらがな以外の文字は区切り（None）にする。"""
    assert split_moras("きっとん今ゔぁ") == [
        Mora("き", "i", 0),
        Mora("っ", GEMINATE_MARK, 1),
        Mora("と", "o", 2),
        Mora("ん", MORAIC_NASAL_MARK, 3),
        None,
        Mora("ゔぁ", "a", 5),
    ]


def test_split_moras_keeps_leading_small_kana_as_own_mora():
    """前に音が無い小さい字は、それだけで1つの音にする。"""
    assert split_moras("ゃあ") == [Mora("ゃ", "a", 0), Mora("あ", "a", 1)]


def test_is_all_hiragana():
    """空でなく、すべてひらがなかを判定する。"""
    assert is_all_hiragana("あるごす")
    assert not is_all_hiragana("")
    assert not is_all_hiragana("argos")
