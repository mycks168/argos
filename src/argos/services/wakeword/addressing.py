"""発話がARGOSへの話しかけか、人どうしの会話で話題にしているだけかを、Ollamaで判定する。

「アルゴスってさぁ、今日の予定わかる？」と「アルゴスってさぁ、全然反応しないよね」は
出だしが同じで、全文を読まないと見分けられない。家の会話を外部へ送らないよう、LAN内のOllamaを使う。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import requests

from argos.value_types.http_types import PostJson
from argos.value_types.json_types import JsonObject, JsonValue

log = logging.getLogger(__name__)

# 判定の基準だけを書き、例文は入れない。例文の言い回しに判定が引きずられるため。
# 判定を直すときは、この基準の書き方を直し、実際の発話に正解を付けた評価
# （argos-wakeword-trainer の addressing evaluate）で、呼びかけの取りこぼしが増えないことを確かめる。
# 名前の使われ方（呼びかけか話題か）を問うと、句読点の無い長い発話や短い依頼の呼びかけを話題と答えやすい。
# 話し手が誰に向かって話しているかを問うと、名前の入った呼びかけを落とさない。
ADDRESSING_SYSTEM_PROMPT = (
    "家の中で拾った発話の文字起こしです。句読点が無く、話し言葉のままです。"
    "この発話の話し手が、家庭の音声アシスタント「アルゴス」本人に向かって話しているなら argos、"
    "家族など人に向かって話している（アルゴスのことを話題にしている）なら person、"
    "テレビなどの放送なら media を答えてください。"
)
LISTENER_ARGOS = "argos"
LISTENER_PERSON = "person"
LISTENER_MEDIA = "media"
ADDRESSING_RESPONSE_SCHEMA: JsonObject = {
    "type": "object",
    "properties": {"listener": {"type": "string", "enum": [LISTENER_ARGOS, LISTENER_PERSON, LISTENER_MEDIA]}},
    "required": ["listener"],
}
# 応答の直後（追いかけ受付）の発話は「アルゴス」を含まないので、上の問い方では見分けられない。
# 直前のやりとりを会話の履歴として渡し、会話の続きかを問う。
# 「聞き手はアルゴスか人か」と問うと、続きの発話の多くを人向けと答える。
FOLLOWUP_SYSTEM_PROMPT = (
    "あなたは家庭の音声アシスタント「アルゴス」です。"
    "会話の履歴の最後に、アルゴスが応答した直後にマイクが拾った発話があります。"
    "その発話が、アルゴスとの会話の続き（追加の質問、言い直し、お礼、取り消しなど）なら continues を true、"
    "家族どうしの会話やテレビの音声のように、アルゴスとの会話と関係のない発話なら false にしてください。"
)
FOLLOWUP_RESPONSE_SCHEMA: JsonObject = {
    "type": "object",
    "properties": {"continues": {"type": "boolean"}},
    "required": ["continues"],
}
# 長い応答は先頭だけを渡す。会話の続きかどうかは話題が分かれば足り、長いほど判定が遅くなるため
MAX_PREVIOUS_REPLY_CHARS = 200
# 答えは {"listener": "argos"} 程度の短いJSONなので、生成の上限を小さくして待ち時間を抑える
MAX_RESPONSE_TOKENS = 24
MIN_TIMEOUT_SECONDS = 0.05


@dataclass(frozen=True)
class AddressingDecision:
    """判定の結果。is_addressed が None なら判定できなかった（reason に理由）。"""

    is_addressed: bool | None
    elapsed_ms: float
    reason: Literal["judged", "timeout", "error", "bad_response"] = "judged"


@dataclass(frozen=True)
class ConversationTurn:
    """直前のやりとり（利用者の依頼とARGOSの応答）。"""

    request: str
    reply: str


class OllamaAddressingJudge:
    """OllamaのチャットAPIに構造化出力で答えさせる。HTTPの送信は外から渡せるので、実機なしで検証できる。"""

    def __init__(
        self,
        *,
        url: str,
        model: str,
        timeout_seconds: float,
        keep_alive: str = "30m",
        post: PostJson = requests.post,
    ) -> None:
        """接続先、モデル、待つ上限を保持する。"""
        self._url = url.rstrip("/") + "/api/chat"
        self._model = model
        self._timeout_seconds = max(MIN_TIMEOUT_SECONDS, timeout_seconds)
        self._keep_alive = keep_alive
        self._post = post

    def judge(self, transcript: str) -> AddressingDecision:
        """呼びかけを含む発話がARGOSへの話しかけかを判定する。失敗しても例外は投げない。"""
        messages: list[JsonValue] = [
            {"role": "system", "content": ADDRESSING_SYSTEM_PROMPT},
            {"role": "user", "content": transcript.strip()},
        ]
        return self._ask(messages, ADDRESSING_RESPONSE_SCHEMA, _parse_listener)

    def judge_followup(self, previous: ConversationTurn, transcript: str) -> AddressingDecision:
        """応答直後の発話が、直前のやりとりの続きかを判定する。失敗しても例外は投げない。"""
        messages: list[JsonValue] = [
            {"role": "system", "content": FOLLOWUP_SYSTEM_PROMPT},
            {"role": "user", "content": previous.request.strip()},
            {"role": "assistant", "content": previous.reply.strip()[:MAX_PREVIOUS_REPLY_CHARS]},
            {"role": "user", "content": transcript.strip()},
        ]
        return self._ask(messages, FOLLOWUP_RESPONSE_SCHEMA, _parse_continues)

    def _ask(
        self,
        messages: list[JsonValue],
        schema: JsonObject,
        parse: Callable[[JsonObject], bool | None],
    ) -> AddressingDecision:
        """チャットAPIに問い合わせ、答えのJSONを parse で真偽に読む。"""
        started = time.monotonic()

        def finish(
            is_addressed: bool | None, reason: Literal["judged", "timeout", "error", "bad_response"]
        ) -> AddressingDecision:
            """経過時間を付けて結果を作る。"""
            return AddressingDecision(is_addressed, (time.monotonic() - started) * 1000, reason)

        request: JsonObject = {
            "model": self._model,
            "messages": messages,
            "format": schema,
            "stream": False,
            "think": False,
            "keep_alive": self._keep_alive,
            "options": {"temperature": 0, "num_predict": MAX_RESPONSE_TOKENS},
        }
        try:
            response = self._post(self._url, json=request, timeout=self._timeout_seconds)
            response.raise_for_status()
            data = response.json()
        except requests.Timeout:
            return finish(None, "timeout")
        except (requests.RequestException, ValueError) as exc:
            log.warning("話しかけの判定に失敗しました: url=%s model=%s: %s", self._url, self._model, exc)
            return finish(None, "error")
        answer = _parse_answer(data)
        is_addressed = parse(answer) if answer is not None else None
        return finish(is_addressed, "judged" if is_addressed is not None else "bad_response")


def last_conversation_turn(messages: Sequence[Mapping[str, object]]) -> ConversationTurn | None:
    """画面の会話の履歴から、最後の応答と、その前の利用者の依頼を取り出す。無ければNoneを返す。"""
    reply = ""
    for message in reversed(messages):
        role, text = message.get("role"), str(message.get("text") or "").strip()
        if not text:
            continue
        if not reply:
            if role != "assistant":
                return None
            reply = text
        elif role == "user":
            return ConversationTurn(text, reply)
    return None


def _parse_answer(data: object) -> JsonObject | None:
    """Ollamaの応答から、答えのJSON（オブジェクト）を取り出す。形が違えばNoneを返す。"""
    if not isinstance(data, dict):
        return None
    message = data.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        return None
    try:
        answer = json.loads(message["content"])
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def _parse_listener(answer: JsonObject) -> bool | None:
    """話し手がアルゴスに向かって話しているかを読む。"""
    listener = answer.get("listener")
    if listener not in (LISTENER_ARGOS, LISTENER_PERSON, LISTENER_MEDIA):
        return None
    return bool(listener == LISTENER_ARGOS)


def _parse_continues(answer: JsonObject) -> bool | None:
    """会話の続きかを読む。"""
    continues = answer.get("continues")
    return continues if isinstance(continues, bool) else None
