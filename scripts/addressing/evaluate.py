"""話しかけの判定（確認2）を、例文の集まりで測る。

例文は判定の指示文には入れない。指示文やモデルを変えたとき、1つの例文に合わせて
直すのではなく、例文全体の正解率で良し悪しを決めるために使う。

- cases.jsonl: ウェイクワードで受け付けた発話（「アルゴス」が呼びかけか、話題か）
- followup_cases.jsonl: 応答直後の追いかけ受付の発話（直前のやりとりの続きか）

使い方:
    uv run python scripts/addressing/evaluate.py [--url URL] [--model MODEL]
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from argos.services.wakeword.addressing import AddressingDecision, ConversationTurn, OllamaAddressingJudge

CASES_DIR = Path(__file__).parent
WAKEWORD_CASES_PATH = CASES_DIR / "cases.jsonl"
FOLLOWUP_CASES_PATH = CASES_DIR / "followup_cases.jsonl"
DEFAULT_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class EvaluationCase:
    """例文1つと、期待する判定。previous は追いかけ受付の例文だけが持つ直前のやりとり。"""

    text: str
    expected: bool
    previous: ConversationTurn | None = None


def load_cases(path: Path, expected_key: str) -> list[EvaluationCase]:
    """例文の集まり（1行1件のJSON）を読む。"""
    cases: list[EvaluationCase] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            previous = ConversationTurn(record["request"], record["reply"]) if "request" in record else None
            cases.append(EvaluationCase(str(record["text"]), bool(record[expected_key]), previous))
        except (ValueError, KeyError) as exc:
            raise ValueError(f"例文を読めません: {path}:{line_number}: {exc}") from exc
    return cases


def evaluate(title: str, cases: list[EvaluationCase], judge: Callable[[EvaluationCase], AddressingDecision]) -> None:
    """例文ごとの判定と、正解率・かかった時間を表示する。"""
    print(f"== {title}")
    correct_count = 0
    elapsed_ms: list[float] = []
    for case in cases:
        decision = judge(case)
        is_correct = decision.is_addressed == case.expected
        correct_count += is_correct
        elapsed_ms.append(decision.elapsed_ms)
        mark = "OK" if is_correct else "NG"
        expected, judged = f"{case.expected!s:5}", f"{decision.is_addressed!s:5}"
        print(f"{mark} 期待={expected} 判定={judged} {decision.elapsed_ms:5.0f}ms {case.text}")
    print(
        f"正解 {correct_count}/{len(cases)}  中央値 {statistics.median(elapsed_ms):.0f}ms  最大 {max(elapsed_ms):.0f}ms"
    )


def main() -> None:
    """2つの例文の集まりを測る。"""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:11434", help="OllamaのURL")
    parser.add_argument("--model", default="gemma4:e4b", help="判定に使うモデル")
    args = parser.parse_args()

    judge = OllamaAddressingJudge(url=args.url, model=args.model, timeout_seconds=DEFAULT_TIMEOUT_SECONDS)
    evaluate("誰に向かって話しているか", load_cases(WAKEWORD_CASES_PATH, "addressed"), lambda case: judge.judge(case.text))
    evaluate(
        "会話の続きか",
        load_cases(FOLLOWUP_CASES_PATH, "continues"),
        lambda case: judge.judge_followup(case.previous or ConversationTurn("", ""), case.text),
    )


if __name__ == "__main__":
    main()
