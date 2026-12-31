"""発話を、ローカルの軽量 LLM（ollama の JSON 分類）でツールに振り分ける。

ツールで片付く発話（地図の拡大、画面配置など）は、エージェントを呼ばずに ARGOS がその場で実行する。
どのツールにも当たらない、時間切れ、エラーのときは None を返し、呼び出し側は今までどおり
エージェントへ渡す。エージェントは振り分けがあることを知らない。

ベクトル検索で候補を絞り、LLM に1つ選ばせ、選んだツールを今頼まれているかを LLM に確かめさせる。
ツールの実行は呼び出し側に任せ、ここでは行わない。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

import requests

from argos.config.ollama_endpoint import OllamaEndpoint
from argos.router.embedding_client import EmbeddingError
from argos.router.registry import ToolRegistry
from argos.router.route_questions import NO_TOOL, REQUESTED, RouteQuestion, confirm_question, select_question
from argos.router.tool_spec import ToolError, ToolSpec
from argos.value_types.http_types import PostJson
from argos.value_types.json_types import JsonObject

log = logging.getLogger(__name__)

MIN_TIMEOUT_SECONDS = 0.05
# 答えの JSON（tool・args）が収まる長さ。長い出力は打ち切りとして扱う
MAX_ANSWER_TOKENS = 96


class CandidateSearch(Protocol):
    """発話に近いツールを絞り込む役（ToolIndex）。"""

    def search(self, text: str, tools: Mapping[str, ToolSpec], timeout_seconds: float) -> list[str]:
        """発話に近い順にツールの名前を返す。探せなければ EmbeddingError を送出する。"""


class _NoRouteError(Exception):
    """ツールが決まらなかったことを、理由の短い符号とともに伝える。"""

    def __init__(self, reason: str) -> None:
        """記録に残す理由（timeout・bad_response など）を受け取る。"""
        super().__init__(reason)
        self.reason = reason


class _Deadline:
    """振り分け全体の残り時間。質問が複数あっても、合計の待ち時間を設定の上限に収める。"""

    def __init__(self, timeout_seconds: float) -> None:
        """全体の待ち時間を受け取り、数え始める。"""
        self._started = time.monotonic()
        self._timeout_seconds = timeout_seconds

    def remaining_seconds(self) -> float:
        """残り時間を返す。使い切っていたら _NoRouteError を送出する。"""
        remaining = self._timeout_seconds - (time.monotonic() - self._started)
        if remaining <= 0:
            raise _NoRouteError("timeout")
        return remaining

    def elapsed_ms(self) -> float:
        """数え始めてからの経過時間をミリ秒で返す。"""
        return (time.monotonic() - self._started) * 1000


def _request_body(endpoint: OllamaEndpoint, text: str, question: RouteQuestion) -> JsonObject:
    """ollama の /api/chat に送る、JSON Schema 付きの問い合わせを組み立てる。"""
    return {
        "model": endpoint.model,
        "messages": [
            {"role": "system", "content": question.instruction},
            {"role": "user", "content": text.strip()},
        ],
        "format": question.answer_schema(),
        "stream": False,
        "think": False,
        "keep_alive": endpoint.keep_alive,
        "options": {"temperature": 0, "num_predict": MAX_ANSWER_TOKENS},
    }


def _answer_from_response(data: object, keys: set[str]) -> dict[str, object]:
    """ollama の応答から答えの JSON を取り出す。形が違えば _NoRouteError を送出する。"""
    if not isinstance(data, dict):
        raise _NoRouteError("bad_response")
    if data.get("done_reason") == "length":
        raise _NoRouteError("truncated")
    message = data.get("message")
    if data.get("done") is False or not isinstance(message, dict) or message.get("tool_calls"):
        raise _NoRouteError("bad_response")
    content = message.get("content")
    if not isinstance(content, str):
        raise _NoRouteError("bad_response")
    try:
        answer = json.loads(content)
    except ValueError as exc:
        raise _NoRouteError("bad_json") from exc
    if not isinstance(answer, dict) or set(answer) != keys:
        raise _NoRouteError("bad_response")
    return answer


def _selected_tool(answer: dict[str, object], tools: Mapping[str, ToolSpec]) -> tuple[ToolSpec, dict[str, str]]:
    """答えから、選ばれたツールと検証済みの引数を返す。使えなければ _NoRouteError を送出する。"""
    name, args = answer["tool"], answer["args"]
    if name == NO_TOOL:
        raise _NoRouteError("agent")
    if not isinstance(name, str) or name not in tools:
        raise _NoRouteError("unknown_tool")
    if not isinstance(args, dict):
        raise _NoRouteError("bad_response")
    try:
        return tools[name], tools[name].validate_args(args)
    except ToolError as exc:
        # 引数が足りない・おかしいときは実行せず、エージェントへ渡す。
        raise _NoRouteError(f"invalid_args:{name}:{exc}") from exc


@dataclass(frozen=True)
class RouteDecision:
    """振り分けの結果。tool が None ならエージェントへ渡す。"""

    tool: str | None
    args: dict[str, str] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    reason: str = ""


class FastRouter:
    """候補の絞り込み・ツール選び・頼まれているかの確認の順に進め、操作か委譲かを決める。"""

    def __init__(
        self, registry: ToolRegistry, endpoint: OllamaEndpoint, candidates: CandidateSearch, *, post: PostJson = requests.post
    ) -> None:
        """ツール置き場と、問い合わせ先の ollama と、候補を絞る役を受け取る。"""
        self._registry = registry
        self._endpoint = endpoint
        self._candidates = candidates
        self._url = endpoint.url.rstrip("/") + "/api/chat"
        self._timeout = max(MIN_TIMEOUT_SECONDS, float(endpoint.timeout_seconds))
        self._post = post

    def decide(self, text: str) -> RouteDecision:
        """発話を振り分ける。ツールが決まらなければ tool=None を返す（例外は投げない）。"""
        deadline = _Deadline(self._timeout)
        try:
            name, args = self._route(text, deadline)
        except _NoRouteError as exc:
            return RouteDecision(None, {}, deadline.elapsed_ms(), exc.reason)
        return RouteDecision(name, args, deadline.elapsed_ms(), "tool")

    def _route(self, text: str, deadline: _Deadline) -> tuple[str, dict[str, str]]:
        """実行するツールと引数を返す。決まらなければ _NoRouteError を送出する。"""
        tools = {name: spec for name, spec in self._registry.tools().items() if spec.has_all_choices}
        if not tools:
            raise _NoRouteError("no_tools")
        if not text.strip():
            raise _NoRouteError("empty")
        candidates = self._candidate_tools(text, tools, deadline)
        spec, values = _selected_tool(self._ask(text, select_question(candidates), deadline), candidates)
        relation = self._ask(text, confirm_question(spec, values), deadline)["kind"]
        if relation != REQUESTED:
            raise _NoRouteError(f"{relation}:{spec.name}")
        return spec.name, values

    def _candidate_tools(self, text: str, tools: Mapping[str, ToolSpec], deadline: _Deadline) -> dict[str, ToolSpec]:
        """発話に近いツールだけを、近い順に並べて返す。"""
        try:
            names = self._candidates.search(text.strip(), tools, deadline.remaining_seconds())
        except EmbeddingError as exc:
            log.warning("ツールの候補を絞れないため、エージェントへ渡します: %s", exc)
            raise _NoRouteError(exc.reason) from exc
        # 索引は全部のツールで作るので、発話ごとの条件（only_when・spoken_as）は検索のあとで当てはめる。
        candidates = {name: spec for name in names if (spec := tools[name].for_utterance(text)) is not None}
        if not candidates:
            raise _NoRouteError("no_candidates")
        return candidates

    def _ask(self, text: str, question: RouteQuestion, deadline: _Deadline) -> dict[str, object]:
        """ollama に質問し、答えの JSON を返す。通信や答えの形がおかしければ _NoRouteError を送出する。"""
        body = _request_body(self._endpoint, text, question)
        try:
            response = self._post(self._url, json=body, timeout=deadline.remaining_seconds())
            response.raise_for_status()
            data = response.json()
        except requests.Timeout as exc:
            raise _NoRouteError("timeout") from exc
        except (requests.RequestException, ValueError) as exc:
            log.warning("振り分けの問い合わせに失敗しました: url=%s error=%s", self._url, exc)
            raise _NoRouteError("error") from exc
        return _answer_from_response(data, set(question.answer_fields))

    def spec(self, name: str) -> ToolSpec:
        """ツールの定義を返す。"""
        return self._registry.get(name)
