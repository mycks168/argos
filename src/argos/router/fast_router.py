"""発話を、ローカルの軽量 LLM（ollama の JSON 分類）でツールに振り分ける。

ツールで片付く発話（地図の拡大、画面配置など）は、エージェントを呼ばずに ARGOS がその場で実行する。
どのツールにも当たらない、時間切れ、エラーのときは None を返し、呼び出し側は今までどおり
エージェントへ渡す。エージェントは振り分けがあることを知らない。

曖昧な発話は積極的にエージェントへ渡す。ツールの実行は呼び出し側に任せ、ここでは行わない。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

import requests

from argos.http_types import PostJson
from argos.json_types import JsonObject
from argos.router.registry import ToolError, ToolRegistry, ToolSpec

log = logging.getLogger(__name__)

ROUTER_SYSTEM_PROMPT = (
    "発話全体で、利用者が今してほしい具体的な単一操作と、その対象・必要引数がそろう場合だけdirect_command。"
    "丁寧な依頼や、ツールで答えられる残り時間などの照会も含む。"
    "状況報告・機能説明・開発修正・否定・引用・複数操作・対象を特定できない依頼はagent。"
    "否定を反対の操作へ置き換えたり、発話の一部だけを命令として取り出したりしない。"
    "不足を推測する必要があればagent。agentはtool=none,args={}。引数は発話にある値だけ。\n\nツール一覧:\n"
)


def _tool_catalog(tools: dict[str, ToolSpec]) -> str:
    """検証時と同じ書式で、ツールの説明と引数を列挙する。"""
    lines = []
    for name, spec in tools.items():
        params = []
        for param in spec.params:
            required = "必須" if param.required else "任意"
            kind = "/".join(param.choices) if param.type == "enum" else param.type
            params.append(f"{param.name}({required}:{kind}) {param.description}".strip())
        suffix = " | 引数: " + ", ".join(params) if params else ""
        lines.append(f"- {name}: {spec.description}{suffix}")
    return "\n".join(lines)


MIN_TIMEOUT_SECONDS = 0.05
# 分類結果の JSON（kind・tool・args）が収まる長さ。長い出力は打ち切りとして扱う
MAX_DECISION_TOKENS = 96
DECISION_KEYS = {"kind", "tool", "args"}


@dataclass(frozen=True)
class OllamaEndpoint:
    """振り分けに使う ollama の接続先・モデルと、問い合わせの待ち時間・モデルを置いておく時間。"""

    url: str
    model: str
    timeout_seconds: float = 0.8
    keep_alive: str = "30m"


class _NoRouteError(Exception):
    """ツールが決まらなかったことを、理由の短い符号とともに伝える。"""

    def __init__(self, reason: str) -> None:
        """記録に残す理由（timeout・bad_response など）を受け取る。"""
        super().__init__(reason)
        self.reason = reason


def _elapsed_ms(started: float) -> float:
    """振り分けを始めてからの経過時間をミリ秒で返す。"""
    return (time.monotonic() - started) * 1000


def _request_body(endpoint: OllamaEndpoint, text: str, tools: dict[str, ToolSpec]) -> JsonObject:
    """ollama の /api/chat に送る、JSON Schema 付きの問い合わせを組み立てる。"""
    return {
        "model": endpoint.model,
        "messages": [
            {"role": "system", "content": ROUTER_SYSTEM_PROMPT + _tool_catalog(tools)},
            {"role": "user", "content": text.strip()},
        ],
        "format": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["agent", "direct_command"]},
                "tool": {"type": "string", "enum": ["none", *tools]},
                "args": {"type": "object"},
            },
            "required": ["kind", "tool", "args"],
        },
        "stream": False,
        "think": False,
        "keep_alive": endpoint.keep_alive,
        "options": {"temperature": 0, "num_predict": MAX_DECISION_TOKENS},
    }


def _decision_from_response(data: object) -> dict[str, object]:
    """ollama の応答から分類結果（kind・tool・args）を取り出す。形が違えば _NoRouteError を送出する。"""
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
        decision = json.loads(content)
    except ValueError as exc:
        raise _NoRouteError("bad_json") from exc
    if not isinstance(decision, dict) or set(decision) != DECISION_KEYS:
        raise _NoRouteError("bad_response")
    return decision


def _tool_from_decision(decision: dict[str, object], tools: dict[str, ToolSpec]) -> tuple[str, dict[str, object]]:
    """分類結果から実行するツールと引数を返す。エージェントへ渡すときは _NoRouteError を送出する。"""
    kind, name, args = decision["kind"], decision["tool"], decision["args"]
    if kind not in ("agent", "direct_command") or not isinstance(args, dict):
        raise _NoRouteError("bad_response")
    if kind == "agent" or name == "none":
        # エージェント行きなのにツールや引数が付いているのは、分類が崩れている
        raise _NoRouteError("bad_response" if name != "none" or args else "agent")
    if not isinstance(name, str) or name not in tools:
        raise _NoRouteError("unknown_tool")
    try:
        tools[name].validate_args(args)
    except ToolError as exc:
        # 引数が足りない・おかしいときは実行せず、エージェントへ渡す。
        raise _NoRouteError(f"invalid_args:{name}:{exc}") from exc
    return name, args


@dataclass(frozen=True)
class RouteDecision:
    """振り分けの結果。tool が None ならエージェントへ渡す。"""

    tool: str | None
    args: dict[str, object] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    reason: str = ""


class FastRouter:
    """ollama の /api/chat に JSON Schema を渡し、操作か委譲かを分類する。"""

    def __init__(self, registry: ToolRegistry, endpoint: OllamaEndpoint, *, post: PostJson = requests.post) -> None:
        """ツール置き場と、問い合わせ先の ollama を受け取る。"""
        self._registry = registry
        self._endpoint = endpoint
        self._url = endpoint.url.rstrip("/") + "/api/chat"
        self._timeout = max(MIN_TIMEOUT_SECONDS, float(endpoint.timeout_seconds))
        self._post = post

    def decide(self, text: str) -> RouteDecision:
        """発話を振り分ける。ツールが決まらなければ tool=None を返す（例外は投げない）。"""
        started = time.monotonic()
        try:
            name, args = self._route(text)
        except _NoRouteError as exc:
            return RouteDecision(None, {}, _elapsed_ms(started), exc.reason)
        return RouteDecision(name, args, _elapsed_ms(started), "tool")

    def _route(self, text: str) -> tuple[str, dict[str, object]]:
        """発話を ollama に問い合わせ、実行するツールと引数を返す。決まらなければ _NoRouteError を送出する。"""
        tools = self._registry.tools()
        if not tools:
            raise _NoRouteError("no_tools")
        if not text.strip():
            raise _NoRouteError("empty")
        data = self._ask(_request_body(self._endpoint, text, tools))
        return _tool_from_decision(_decision_from_response(data), tools)

    def _ask(self, body: JsonObject) -> object:
        """ollama へ問い合わせて応答の JSON を返す。通信に失敗したら _NoRouteError を送出する。"""
        try:
            response = self._post(self._url, json=body, timeout=self._timeout)
            response.raise_for_status()
            return response.json()
        except requests.Timeout as exc:
            raise _NoRouteError("timeout") from exc
        except (requests.RequestException, ValueError) as exc:
            log.warning("振り分けの問い合わせに失敗しました: url=%s error=%s", self._url, exc)
            raise _NoRouteError("error") from exc

    def spec(self, name: str) -> ToolSpec:
        """ツールの定義を返す。"""
        return self._registry.get(name)
