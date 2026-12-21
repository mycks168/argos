"""発話の語尾から、処理開始の一言を選ぶ規則。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PhraseRule:
    """この語尾で終わる発話には、この一言を返すという規則。"""

    keywords: tuple[str, ...]
    phrase: str


def parse_rules(data: object) -> tuple[PhraseRule, ...]:
    """規則ファイルを読んだ値から、使える規則だけを取り出す。

    語尾か一言が欠けた規則は、照合しても意味がないため捨てる。
    """
    if not isinstance(data, dict):
        return ()
    raw_rules = data.get("rules")
    if not isinstance(raw_rules, list):
        return ()
    return tuple(rule for rule in (_parse_rule(item) for item in raw_rules) if rule is not None)


def _parse_rule(item: object) -> PhraseRule | None:
    """規則1件を読み、語尾と一言がそろっていなければ None を返す。"""
    if not isinstance(item, dict):
        return None
    keywords = item.get("keywords")
    phrase = item.get("phrase")
    if not isinstance(keywords, list) or not isinstance(phrase, str) or not phrase:
        return None
    usable_keywords = tuple(keyword for keyword in keywords if isinstance(keyword, str) and keyword)
    if not usable_keywords:
        return None
    return PhraseRule(keywords=usable_keywords, phrase=phrase)


def match_phrase(text: str, rules: tuple[PhraseRule, ...]) -> str | None:
    """発話の語尾に合う最初の規則の一言を返す。合うものがなければ None を返す。"""
    stripped = text.strip()
    for rule in rules:
        if any(stripped.endswith(keyword) for keyword in rule.keywords):
            return rule.phrase
    return None
