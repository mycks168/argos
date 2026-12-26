"""対話での設定の、質問と答えの受け取り。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, NamedTuple


class BoolAnswers(NamedTuple):
    """yes/no の答えに対応して、設定へ書く値。"""

    yes: str
    no: str


TRUE_FALSE = BoolAnswers("true", "false")


@dataclass(frozen=True)
class Prompt:
    """対話での質問の受け取りと、案内の表示。"""

    ask: Callable[[str], str]
    tell: Callable[[str], None]


CONSOLE_PROMPT = Prompt(input, print)


def ask_url(values: dict[str, str], key: str, label: str, *, input_func: Callable[[str], str]) -> None:
    """URL文字列を対話入力で更新する。"""
    current = values.get(key, "")
    answer = input_func(f"{label} [{current or '未設定'}]: ").strip()
    if answer:
        values[key] = answer


def ask_text(values: dict[str, str], key: str, label: str, *, input_func: Callable[[str], str]) -> None:
    """任意の文字列を対話入力で更新する。"""
    current = values.get(key, "")
    display = "設定済み" if current else "未設定"
    answer = input_func(f"{label} [{display}]: ").strip()
    if answer.lower() in {"-", "none", "null", "なし", "無効"}:
        values[key] = ""
        return
    if answer:
        values[key] = answer


def ask_bool(
    values: dict[str, str],
    key: str,
    label: str,
    *,
    answers: BoolAnswers = TRUE_FALSE,
    input_func: Callable[[str], str],
) -> None:
    """yes/no入力で設定値を更新する。答えに対応する値は answers で決める。"""
    current = values.get(key, "")
    answer = input_func(f"{label}? y/n [{current or '未設定'}]: ").strip().lower()
    if answer in {"y", "yes", "1", "true"}:
        values[key] = answers.yes
    elif answer in {"n", "no", "0", "false"}:
        values[key] = answers.no


def unique(values: list[str]) -> list[str]:
    """順序を保って重複を除く。"""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result
