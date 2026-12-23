"""処理開始の一言を、規則ファイルと候補から選ぶ。"""

from __future__ import annotations

import logging
import random
from pathlib import Path

import yaml

from argos.services.acknowledgement.phrase_rules import (
    PhraseRule,
    match_phrase,
    parse_rules,
)

log = logging.getLogger(__name__)

# 本体と同じ場所に置き、言い回しの変更をコードの変更と同じ手順で扱えるようにする。
DEFAULT_RULES_PATH = Path(__file__).with_name("rules.yml")


class AcknowledgementSelector:
    """発話の語尾に合う一言を選び、合わなければ候補からランダムに選ぶ。"""

    def __init__(self, rules_path: Path = DEFAULT_RULES_PATH) -> None:
        """規則ファイルの場所を受け取る。"""
        self._rules_path = rules_path

    def select_phrase(self, user_text: str, candidates: tuple[str, ...]) -> str:
        """発話に合う一言を返す。規則に合わなければ候補からランダムに返す。"""
        phrase = match_phrase(user_text, self._load_rules())
        return phrase or random.choice(candidates)

    def _load_rules(self) -> tuple[PhraseRule, ...]:
        """規則ファイルを毎回読み直す。

        書き換えを ARGOS の再起動なしで次の発話から効かせるため、読み込み結果を保持しない。
        読めないときは規則なしとして扱い、ランダム選択に任せる。
        """
        try:
            text = self._rules_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        except OSError as error:
            log.warning("相づちの規則ファイルを読めませんでした: %s: %s", self._rules_path, error)
            return ()
        try:
            return parse_rules(yaml.safe_load(text))
        except yaml.YAMLError as error:
            log.warning("相づちの規則ファイルの書き方が正しくありません: %s: %s", self._rules_path, error)
            return ()
