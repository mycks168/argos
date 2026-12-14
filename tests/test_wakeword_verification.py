import pytest

from argos.config import DEFAULT_WAKEWORD_ALIASES
from argos.services.wakeword.verification import (
    AcceptedUtterance,
    RejectedUtterance,
    WakewordLocation,
    check_wakeword_utterance,
    find_wakeword,
    parse_verify_mode,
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

    assert checked == AcceptedUtterance(expected, is_verified=True)


def test_wakeword_mode_keeps_wakeword_used_inside_sentence():
    """直後に区切りが無い文中の呼びかけは文の一部なので、全文を残す。"""
    checked = check_wakeword_utterance("ねぇアルゴスの設定ってどこ", DEFAULT_WAKEWORD_ALIASES, "wakeword")

    assert checked == AcceptedUtterance("ねぇアルゴスの設定ってどこ", is_verified=True)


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

    assert check_wakeword_utterance("アルゴス、唐揚げ", aliases, "off") == AcceptedUtterance("唐揚げ", False)
    assert check_wakeword_utterance("今日はアルゴスの話", aliases, "off") == AcceptedUtterance(
        "今日はアルゴスの話", False
    )
    assert check_wakeword_utterance("ねぇ、アルゴス、天気", aliases, "off") == AcceptedUtterance(
        "ねぇ、アルゴス、天気", False
    )
    assert check_wakeword_utterance("テレビの音です", aliases, "off") == AcceptedUtterance("テレビの音です", False)


def test_find_wakeword_uses_configured_aliases_and_earliest_match():
    """設定した別名だけを探し、最初に現れた位置を返す。"""
    aliases = ("ジャービス", "jarvis")

    assert find_wakeword("ねぇ Jarvis、ジャービス", aliases) == WakewordLocation(3, 9)
    assert find_wakeword("アルゴス こんにちは", aliases) is None
    assert find_wakeword("こんにちは", ("", "ジャービス")) is None


def test_remove_wakeword_without_location_returns_stripped_text():
    """呼びかけが見つからなければ、前後の空白だけを除く。"""
    assert remove_wakeword("  天気は  ", None, allow_inner=True) == "天気は"


@pytest.mark.parametrize(("value", "expected"), [("off", "off"), (" WakeWord ", "wakeword"), ("intent", "intent"), ("false", "off")])
def test_parse_verify_mode(value, expected):
    """確かめ方の設定値を読む。YAMLで真偽値として読まれた off も受け付ける。"""
    assert parse_verify_mode(value) == expected


def test_parse_verify_mode_rejects_unknown_value():
    """未対応の確かめ方は、設定名を含めて失敗する。"""
    with pytest.raises(ValueError, match="wakeword.verify"):
        parse_verify_mode("always")
