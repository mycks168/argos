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
from collections.abc import Mapping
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


@dataclass(frozen=True)
class RouteDecision:
    """振り分けの結果。tool が None ならエージェントへ渡す。"""

    tool: str | None
    args: dict[str, object] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    reason: str = ""


class FastRouter:
    """ollama の /api/chat に JSON Schema を渡し、操作か委譲かを分類する。"""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        url: str,
        model: str,
        timeout_seconds: float = 0.8,
        keep_alive: str = "30m",
        post: PostJson = requests.post,
    ) -> None:
        """ツール置き場、ollama の URL・モデル・待ち時間を受け取る。"""
        self._registry = registry
        self._url = url.rstrip("/") + "/api/chat"
        self._model = model
        self._timeout = max(0.05, float(timeout_seconds))
        self._keep_alive = keep_alive
        self._post = post

    def decide(self, text: str) -> RouteDecision:
        """発話を振り分ける。ツールが決まらなければ tool=None を返す（例外は投げない）。"""
        started = time.monotonic()

        def done(tool: str | None, args: Mapping[str, object] | None = None, reason: str = "") -> RouteDecision:
            """経過時間を付けて結果を作る。"""
            return RouteDecision(tool, dict(args or {}), (time.monotonic() - started) * 1000, reason)

        tools = self._registry.tools()
        if not tools or not text.strip():
            return done(None, reason="no_tools" if not tools else "empty")
        body: JsonObject = {
            "model": self._model,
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
            "keep_alive": self._keep_alive,
            "options": {"temperature": 0, "num_predict": 96},
        }
        try:
            response = self._post(self._url, json=body, timeout=self._timeout)
            response.raise_for_status()
            data = response.json()
        except requests.Timeout:
            return done(None, reason="timeout")
        except (requests.RequestException, ValueError) as exc:
            log.warning("振り分けの問い合わせに失敗しました: %s", exc)
            return done(None, reason="error")
        if not isinstance(data, dict):
            return done(None, reason="bad_response")
        if data.get("done_reason") == "length":
            return done(None, reason="truncated")
        message = data.get("message")
        if data.get("done") is False or not isinstance(message, dict) or message.get("tool_calls"):
            return done(None, reason="bad_response")
        content = message.get("content")
        if not isinstance(content, str):
            return done(None, reason="bad_response")
        try:
            decision = json.loads(content)
        except ValueError:
            return done(None, reason="bad_json")
        if not isinstance(decision, dict) or set(decision) != {"kind", "tool", "args"}:
            return done(None, reason="bad_response")
        kind, name, args = decision["kind"], decision["tool"], decision["args"]
        if kind not in ("agent", "direct_command") or not isinstance(args, dict):
            return done(None, reason="bad_response")
        if kind == "agent" or name == "none":
            if name != "none" or args:
                return done(None, reason="bad_response")
            return done(None, reason="agent")
        if not isinstance(name, str) or name not in tools:
            return done(None, reason="unknown_tool")
        try:
            tools[name].validate_args(args)
        except ToolError as exc:
            # 引数が足りない・おかしいときは実行せず、エージェントへ渡す。
            return done(None, reason=f"invalid_args:{name}:{exc}")
        return done(name, args, reason="tool")

    def spec(self, name: str) -> ToolSpec:
        """ツールの定義を返す。"""
        return self._registry.get(name)
