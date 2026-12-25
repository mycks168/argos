import pytest

from argos.config.defaults import DEFAULT_WAKEWORD_ALIASES
from argos.config.wakeword_verify import parse_verify_mode
from argos.services.wakeword.verification import (
    AcceptedUtterance,
    RejectedUtterance,
    WakewordLocation,
    check_wakeword_utterance,
    find_wakeword,
    remove_wakeword,
)


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        ("ねぇ、アルゴス、明日の天気は？", "明日の天気は？"),
        ("そうだ、アルゴス、リビングの電気消して", "リビングの電気消して"),
        ("アルゴス、タイマー3分", "タイマー3分"),
        ("ｱﾙｺﾞｽ 今何時", "今何時"),
        ("ねえ あるごす 今何時", "今何時"),
        ("ARGOS, what time is it", "what time is it"),
        ("アルゴース、電気つけて", "電気つけて"),
    ],
)
def test_wakeword_mode_accepts_wakeword_anywhere(transcript, expected):
    """呼びかけの前に言葉が付いても、表記が揺れても、呼びかけを除いて受け付ける。"""
    checked = check_wakeword_utterance(transcript, DEFAULT_WAKEWORD_ALIASES, "wakeword")

    assert checked == AcceptedUtterance(expected, is_verified=True, transcript=transcript)


def test_wakeword_mode_keeps_wakeword_used_inside_sentence():
    """直後に区切りが無い文中の呼びかけは文の一部なので、全文を残す。"""
    checked = check_wakeword_utterance("ねぇアルゴスの設定ってどこ", DEFAULT_WAKEWORD_ALIASES, "wakeword")

    assert checked == AcceptedUtterance("ねぇアルゴスの設定ってどこ", True, "ねぇアルゴスの設定ってどこ")


@pytest.mark.parametrize("transcript", ["今日のアルゴリズムの話", "テレビの音です", "あるごと に"])
def test_wakeword_mode_rejects_without_wakeword(transcript):
    """呼びかけが無い発話は破棄する。似た言葉（アルゴリズム）も呼びかけとみなさない。"""
    checked = check_wakeword_utterance(transcript, DEFAULT_WAKEWORD_ALIASES, "wakeword")

    assert checked == RejectedUtterance("wakeword_missing")


def test_wakeword_only_utterance_is_rejected():
    """呼びかけしか無い発話は破棄する。"""
    for mode in ("off", "wakeword"):
        checked = check_wakeword_utterance("アルゴス。", DEFAULT_WAKEWORD_ALIASES, mode)
        assert checked == RejectedUtterance("wakeword_only")
    checked = check_wakeword_utterance("ねぇ、アルゴス。", DEFAULT_WAKEWORD_ALIASES, "wakeword")
    assert checked == RejectedUtterance("wakeword_only")


def test_off_mode_strips_only_leading_wakeword():
    """確かめない設定では、先頭の呼びかけだけを除き、呼びかけが無くても受け付ける。"""
    aliases = DEFAULT_WAKEWORD_ALIASES

    for transcript, expected in [
        ("アルゴス、唐揚げ", "唐揚げ"),
        ("今日はアルゴスの話", "今日はアルゴスの話"),
        ("ねぇ、アルゴス、天気", "ねぇ、アルゴス、天気"),
        ("テレビの音です", "テレビの音です"),
    ]:
        checked = check_wakeword_utterance(transcript, aliases, "off")
        assert checked == AcceptedUtterance(expected, False, transcript)


def test_find_wakeword_uses_configured_aliases_and_earliest_match():
    """設定した別名だけを探し、最初に現れた位置を返す。"""
    aliases = ("ジャービス", "jarvis")

    assert find_wakeword("ねぇ Jarvis、ジャービス", aliases) == WakewordLocation(3, 9, "jarvis")
    assert find_wakeword("アルゴス こんにちは", aliases) is None
    assert find_wakeword("こんにちは", ("", "ジャービス")) is None


def test_remove_wakeword_without_location_returns_stripped_text():
    """呼びかけが見つからなければ、前後の空白だけを除く。"""
    assert remove_wakeword("  天気は  ", None, allow_inner=True) == "天気は"


@pytest.mark.parametrize(
    ("value", "expected"), [("off", "off"), (" WakeWord ", "wakeword"), ("intent", "intent"), ("false", "off")]
)
def test_parse_verify_mode(value, expected):
    """確かめ方の設定値を読む。YAMLで真偽値として読まれた off も受け付ける。"""
    assert parse_verify_mode(value) == expected


def test_parse_verify_mode_rejects_unknown_value():
    """未対応の確かめ方は、設定名を含めて失敗する。"""
    with pytest.raises(ValueError, match="wakeword.verify"):
        parse_verify_mode("always")


def test_near_sound_accepts_consonant_mishearing_and_restores_name():
    """子音だけの聞き違い（マルボス）は呼びかけとみなし、判定とエージェントには正しい名前で渡す。"""
    checked = check_wakeword_utterance("今さ、マルボス今さ、画面の話", DEFAULT_WAKEWORD_ALIASES, "intent")

    restored = "今さ、アルゴス今さ、画面の話"
    assert checked == AcceptedUtterance(restored, is_verified=True, transcript=restored, is_near_sound=True)
    checked = check_wakeword_utterance("ねぇ、マルボス、明日の天気", DEFAULT_WAKEWORD_ALIASES, "wakeword")
    assert checked == AcceptedUtterance("明日の天気", True, "ねぇ、アルゴス、明日の天気", True)


@pytest.mark.parametrize("transcript", ["今日のアルゴリズムの話", "あるもの全部", "ある午後す", "まるぼ"])
def test_near_sound_rejects_different_vowels_or_breaks(transcript):
    """母音の並びが違う言葉、漢字で区切られた音、短すぎる音は呼びかけとみなさない。"""
    assert check_wakeword_utterance(transcript, DEFAULT_WAKEWORD_ALIASES, "wakeword") == RejectedUtterance(
        "wakeword_missing"
    )


def test_near_sound_is_not_used_without_verification():
    """確かめない設定では、音が近いだけの箇所を呼びかけとして取り除かない。"""
    checked = check_wakeword_utterance("マルボス、天気", DEFAULT_WAKEWORD_ALIASES, "off")

    assert checked == AcceptedUtterance("マルボス、天気", False, "マルボス、天気", False)


def test_near_sound_follows_configured_name():
    """照合の条件は設定した別名から作る。名前を変えれば、その名前に近い音に当たる。"""
    aliases = ("ジャスミン", "jasmine")

    location = find_wakeword("ねえガスミン、電気", aliases, allow_near_sound=True)

    assert location == WakewordLocation(2, 6, "ジャスミン", is_near_sound=True)
    assert find_wakeword("マルボス", aliases, allow_near_sound=True) is None


def test_near_sound_skips_short_and_non_kana_aliases():
    """4音未満の別名と、かなにできない別名には、近い音の照合を使わない。"""
    assert find_wakeword("ママ、来て", ("ナナ",), allow_near_sound=True) is None
    assert find_wakeword("jervis", ("jarvis",), allow_near_sound=True) is None
    assert find_wakeword("ナナ、来て", ("ナナ",), allow_near_sound=True) == WakewordLocation(0, 2, "ナナ")


def test_near_sound_compares_small_kana_and_moraic_sounds():
    """小さい字は前の音にまとめ、「っ」「ん」は同じ音どうしだけを一致とみなす。"""
    aliases = ("ジャッキーン",)

    assert find_wakeword("バッキーン", aliases, allow_near_sound=True) is not None
    assert find_wakeword("バンキーン", aliases, allow_near_sound=True) is None
