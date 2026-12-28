"""振り分けの LLM への2つの質問（どのツールか・今それを頼まれているか）の文面と答えの形。

1つの質問で両方を決めさせると、ツールの顔ぶれによって判断が大きく揺れる。頼まれているかの判断を、
選んだツール1つだけを見せる別の質問にして、ほかのツールの影響を受けないようにする。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from argos.router.tool_spec import ToolSpec
from argos.value_types.json_types import JsonObject

NO_TOOL = "none"
# 今その機能を頼まれているときの答え。これ以外はエージェントへ渡す。
REQUESTED = "request_now"

SELECT_INSTRUCTION = (
    "発話の内容に最も近いツールを1つ選び、発話にある値で引数を埋める。"
    "近いものがなければtool=none,args={}。任意の引数は発話にあるときだけ書く。\n\nツール一覧:\n"
)

# 利用者の発話と機能の関係。頼まれていないと判断した理由は、そのままログに残る。
RELATIONS = {
    REQUESTED: "この機能を今実行してほしい、またはこの機能で分かることを今たずねている",
    "negated": "しないでほしい、しなくてよい",
    "report_or_opinion": "状況報告、感想、願望、過去の話",
    "about_feature": "機能の有無や仕組みの質問、開発や修正の依頼",
    "multiple": "ほかの操作も一緒に頼んでいる",
    "unclear": "「そこ」など対象が発話だけでは分からない",
    "different": "この機能では答えられない別の依頼",
}


@dataclass(frozen=True)
class RouteQuestion:
    """LLM への質問1つ。answer_fields は、答えの JSON に必ず入る項目とその形。"""

    instruction: str
    answer_fields: JsonObject

    def answer_schema(self) -> JsonObject:
        """答えの形を JSON Schema にする。"""
        return {"type": "object", "properties": self.answer_fields, "required": list(self.answer_fields)}


def _tool_catalog(tools: Mapping[str, ToolSpec]) -> str:
    """ツールの説明と引数を列挙する。"""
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


def select_question(tools: Mapping[str, ToolSpec]) -> RouteQuestion:
    """候補のツールから、発話に最も近い1つと引数を選ばせる質問を作る。"""
    return RouteQuestion(
        SELECT_INSTRUCTION + _tool_catalog(tools),
        {"tool": {"type": "string", "enum": [NO_TOOL, *tools]}, "args": {"type": "object"}},
    )


def confirm_question(spec: ToolSpec, values: Mapping[str, str]) -> RouteQuestion:
    """選んだツールを、利用者が今頼んでいるのかを確かめる質問を作る。"""
    relations = "\n".join(f"{name}={meaning}" for name, meaning in RELATIONS.items())
    return RouteQuestion(
        f"利用者の発話と機能の関係を1つ選ぶ。\n機能: {spec.description}\n"
        f"実行内容: {json.dumps(dict(values), ensure_ascii=False)}\n{relations}",
        {"kind": {"type": "string", "enum": list(RELATIONS)}},
    )
