"""話しかけの判定（確認2）を、例文の集まりで測る。

例文は判定の指示文には入れない。指示文やモデルを変えたとき、1つの例文に合わせて
直すのではなく、例文全体の正解率で良し悪しを決めるために使う。

使い方:
    uv run python scripts/addressing/evaluate.py [--url URL] [--model MODEL] [--cases PATH]
"""

from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from argos.services.wakeword.addressing import OllamaAddressingJudge

DEFAULT_CASES_PATH = Path(__file__).with_name("cases.jsonl")
DEFAULT_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class AddressingCase:
    """例文1つと、期待する判定。"""

    text: str
    is_addressed: bool


def load_cases(path: Path) -> list[AddressingCase]:
    """例文の集まり（1行1件のJSON）を読む。"""
    cases: list[AddressingCase] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            cases.append(AddressingCase(str(record["text"]), bool(record["addressed"])))
        except (ValueError, KeyError) as exc:
            raise ValueError(f"例文を読めません: {path}:{line_number}: {exc}") from exc
    return cases


def main() -> None:
    """例文ごとの判定と、正解率・かかった時間を表示する。"""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:11434", help="OllamaのURL")
    parser.add_argument("--model", default="gemma4:e4b", help="判定に使うモデル")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="例文の集まり（JSONL）")
    args = parser.parse_args()

    judge = OllamaAddressingJudge(url=args.url, model=args.model, timeout_seconds=DEFAULT_TIMEOUT_SECONDS)
    cases = load_cases(args.cases)
    correct_count = 0
    elapsed_ms: list[float] = []
    for case in cases:
        decision = judge.judge(case.text)
        is_correct = decision.is_addressed == case.is_addressed
        correct_count += is_correct
        elapsed_ms.append(decision.elapsed_ms)
        mark = "OK" if is_correct else "NG"
        expected, judged = f"{case.is_addressed!s:5}", f"{decision.is_addressed!s:5}"
        print(f"{mark} 期待={expected} 判定={judged} {decision.elapsed_ms:5.0f}ms {case.text}")
    print(
        f"正解 {correct_count}/{len(cases)}  中央値 {statistics.median(elapsed_ms):.0f}ms  最大 {max(elapsed_ms):.0f}ms"
    )


if __name__ == "__main__":
    main()
