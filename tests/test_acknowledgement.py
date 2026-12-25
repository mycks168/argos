"""処理開始の一言を選ぶ規則と選択のテスト。"""

from pathlib import Path

import pytest

from argos.services.acknowledgement.phrase_rules import (
    PhraseRule,
    match_phrase,
    parse_rules,
)
from argos.services.acknowledgement.selector import AcknowledgementSelector

CANDIDATES = ("候補A", "候補B")


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("画面を見て", "今見てみるね。"),
        ("ログを確認してみて", "今見てみるね。"),
        ("この曲知ってる？", "確認するね。"),
        ("天気を調べて", "すぐ調べるね。"),
        ("使い方を教えて", "すぐ調べるね。"),
        ("テストを実行して", "了解。やってみるね。"),
        ("鍵はどこだっけ?", "調べてみるね。"),
        ("充電器ないよね", "調べてみるね。"),
    ],
)
def test_bundled_rules_choose_phrase_by_ending(text: str, phrase: str) -> None:
    """同梱の規則で、語尾に合った一言を選ぶ。"""
    assert AcknowledgementSelector().select_phrase(text, CANDIDATES) == phrase


def test_falls_back_to_candidates_when_no_rule_matches() -> None:
    """どの語尾にも合わなければ、候補から選ぶ。"""
    assert AcknowledgementSelector().select_phrase("こんにちは", CANDIDATES) in CANDIDATES


def test_missing_rules_file_falls_back_to_candidates(tmp_path: Path) -> None:
    """規則ファイルがなければ、候補から選ぶ。"""
    selector = AcknowledgementSelector(tmp_path / "missing.yml")

    assert selector.select_phrase("画面を見て", CANDIDATES) in CANDIDATES


def test_broken_rules_file_is_logged_with_path(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """書き方の壊れた規則ファイルは、場所を記録して候補から選ぶ。"""
    rules_path = tmp_path / "rules.yml"
    rules_path.write_text("rules:\n  - keywords: [", encoding="utf-8")

    assert AcknowledgementSelector(rules_path).select_phrase("画面を見て", CANDIDATES) in CANDIDATES
    assert str(rules_path) in caplog.text


def test_unreadable_rules_file_is_logged_with_path(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """読めない規則ファイル（ここではフォルダ）は、場所を記録して候補から選ぶ。"""
    assert AcknowledgementSelector(tmp_path).select_phrase("画面を見て", CANDIDATES) in CANDIDATES
    assert str(tmp_path) in caplog.text


def test_rules_file_changes_apply_without_restart(tmp_path: Path) -> None:
    """規則ファイルを書き換えると、作り直さなくても次の選択から効く。"""
    rules_path = tmp_path / "rules.yml"
    selector = AcknowledgementSelector(rules_path)
    rules_path.write_text("rules:\n  - keywords: [見て]\n    phrase: 見るね。\n", encoding="utf-8")
    assert selector.select_phrase("画面を見て", CANDIDATES) == "見るね。"

    rules_path.write_text("rules:\n  - keywords: [見て]\n    phrase: 今すぐ見るね。\n", encoding="utf-8")
    assert selector.select_phrase("画面を見て", CANDIDATES) == "今すぐ見るね。"


@pytest.mark.parametrize("data", [None, [], {"rules": "x"}, {"other": []}])
def test_parse_rules_ignores_unexpected_shapes(data: object) -> None:
    """規則の一覧になっていない値からは、規則を取り出さない。"""
    assert parse_rules(data) == ()


def test_parse_rules_skips_incomplete_rules() -> None:
    """語尾か一言が欠けた規則は捨て、そろった規則だけを残す。"""
    data = {
        "rules": [
            "not a rule",
            {"keywords": "見て", "phrase": "見るね。"},
            {"keywords": ["見て"], "phrase": ""},
            {"keywords": ["", 3], "phrase": "見るね。"},
            {"keywords": ["見て", 3], "phrase": "見るね。"},
        ]
    }

    assert parse_rules(data) == (PhraseRule(keywords=("見て",), phrase="見るね。"),)


def test_match_phrase_uses_first_matching_rule_and_ignores_trailing_spaces() -> None:
    """前後の空白を除いた語尾で照らし、先に書いた規則を優先する。"""
    rules = (
        PhraseRule(keywords=("見て",), phrase="先の一言"),
        PhraseRule(keywords=("見て",), phrase="後の一言"),
    )

    assert match_phrase(" 画面を見て \n", rules) == "先の一言"
    assert match_phrase("こんにちは", rules) is None
