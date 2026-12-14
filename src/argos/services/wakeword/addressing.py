"""発話がARGOSへの話しかけか、人どうしの会話で話題にしているだけかを、Ollamaで判定する。

「アルゴスってさぁ、今日の予定わかる？」と「アルゴスってさぁ、全然反応しないよね」は
出だしが同じで、全文を読まないと見分けられない。家の会話を外部へ送らないよう、LAN内のOllamaを使う。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import requests

log = logging.getLogger(__name__)

# 判定の基準だけを書き、例文は入れない。例文の言い回しに判定が引きずられるため。
# 判定を直すときは、この基準の書き方を直し、scripts/addressing/ の例文全体の正解率で良し悪しを決める。
# 「話しかけか」を真偽で直接問うと、名前が入った発話をほぼすべて話しかけと答える。
# 名前が呼びかけ（呼格）として使われているか、話題として使われているかを問うほうが見分けられる。
ADDRESSING_SYSTEM_PROMPT = (
    "家の中で拾った発話の文字起こしが1つ渡されます。"
    "文中の「アルゴス」（家庭の音声アシスタントの名前）が、"
    "呼びかけ（アルゴスに向かって名前を呼んでいる）として使われているか、"
    "話題（アルゴスのことを人に話している、または放送の中の言葉）として使われているかを判定してください。"
)
VOCATIVE_USAGE = "vocative"
TOPIC_USAGE = "topic"
ADDRESSING_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"usage": {"type": "string", "enum": [VOCATIVE_USAGE, TOPIC_USAGE]}},
    "required": ["usage"],
}
# 答えは {"usage": "vocative"} 程度の短いJSONなので、生成の上限を小さくして待ち時間を抑える
MAX_RESPONSE_TOKENS = 24
MIN_TIMEOUT_SECONDS = 0.05


@dataclass(frozen=True)
class AddressingDecision:
    """判定の結果。is_addressed が None なら判定できなかった（reason に理由）。"""

    is_addressed: bool | None
    elapsed_ms: float
    reason: Literal["judged", "timeout", "error", "bad_response"] = "judged"


class OllamaAddressingJudge:
    """OllamaのチャットAPIに構造化出力で答えさせる。HTTPの送信は外から渡せるので、実機なしで検証できる。"""

    def __init__(
        self,
        *,
        url: str,
        model: str,
        timeout_seconds: float,
        keep_alive: str = "30m",
        post: Callable[..., Any] = requests.post,
    ) -> None:
        """接続先、モデル、待つ上限を保持する。"""
        self._url = url.rstrip("/") + "/api/chat"
        self._model = model
        self._timeout_seconds = max(MIN_TIMEOUT_SECONDS, timeout_seconds)
        self._keep_alive = keep_alive
        self._post = post

    def judge(self, transcript: str) -> AddressingDecision:
        """発話がARGOSへの話しかけかを判定する。失敗しても例外は投げず、判定できなかった結果を返す。"""
        started = time.monotonic()

        def finish(
            is_addressed: bool | None, reason: Literal["judged", "timeout", "error", "bad_response"]
        ) -> AddressingDecision:
            """経過時間を付けて結果を作る。"""
            return AddressingDecision(is_addressed, (time.monotonic() - started) * 1000, reason)

        try:
            response = self._post(self._url, json=self._build_request(transcript), timeout=self._timeout_seconds)
            response.raise_for_status()
            data = response.json()
        except requests.Timeout:
            return finish(None, "timeout")
        except (requests.RequestException, ValueError) as exc:
            log.warning("話しかけの判定に失敗しました: url=%s model=%s: %s", self._url, self._model, exc)
            return finish(None, "error")
        is_addressed = _parse_addressed(data)
        return finish(is_addressed, "judged" if is_addressed is not None else "bad_response")

    def _build_request(self, transcript: str) -> dict[str, Any]:
        """OllamaのチャットAPIへ送る本文を作る。"""
        return {
            "model": self._model,
            "messages": [
                {"role": "system", "content": ADDRESSING_SYSTEM_PROMPT},
                {"role": "user", "content": transcript.strip()},
            ],
            "format": ADDRESSING_RESPONSE_SCHEMA,
            "stream": False,
            "think": False,
            "keep_alive": self._keep_alive,
            "options": {"temperature": 0, "num_predict": MAX_RESPONSE_TOKENS},
        }


def _parse_addressed(data: object) -> bool | None:
    """Ollamaの応答から、名前が呼びかけとして使われたかを取り出す。形が違えばNoneを返す。"""
    if not isinstance(data, dict):
        return None
    message = data.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        return None
    try:
        decision = json.loads(message["content"])
    except ValueError:
        return None
    if not isinstance(decision, dict) or decision.get("usage") not in (VOCATIVE_USAGE, TOPIC_USAGE):
        return None
    return bool(decision["usage"] == VOCATIVE_USAGE)
