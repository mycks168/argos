"""ツールの定義（名前・引数・実行するコマンド・返事）の型と、引数の検証。"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from argos.value_types.json_types import JsonObject

# ツール名は LLM の tools API にそのまま渡すため、英数字と _ だけにする。
TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


# display=高速振り分けがその場で実行してよい、agent=エージェントだけが実行する、confirm=エージェントが利用者に確かめてから実行する。
SAFETY_LEVELS = ("display", "agent", "confirm")


# 書いていないツールを高速振り分けで動かさない。あとから足したツールが、発話の取り違えで勝手に動かないようにするため。
DEFAULT_SAFETY = "agent"


PARAM_TYPES = ("string", "integer", "enum")


MAX_STRING_LENGTH = 200


MAX_EXAMPLES = 5


DEFAULT_TIMEOUT_SECONDS = 15.0


# コマンドの中で使える置き換え。引数の名前と重ならないよう予約する。
RESERVED_PLACEHOLDERS = ("python", "skill_dir", "argos_root")


# spoken_as の中で、選択肢の1つに置き換える場所。
CHOICE_PLACEHOLDER = "{choice}"


PLACEHOLDER_PATTERN = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def argos_root() -> Path:
    """ARGOS のリポジトリの場所（src/argos の2つ上）を返す。"""
    return Path(__file__).resolve().parents[3]


class ToolError(Exception):
    """ツールの定義・引数・実行のいずれかが正しくないときの例外。"""


@dataclass(frozen=True)
class ChoicesSource:
    """enum の選択肢の取り出し元。設定ファイルの項目（config）か、1行に1つずつ出すコマンド（command）のどちらか。"""

    config: str = ""
    command: tuple[str, ...] = ()
    refresh_seconds: float = 600.0


@dataclass(frozen=True)
class ToolParam:
    """ツールの引数1つ分の定義。"""

    name: str
    type: str
    description: str = ""
    required: bool = True
    choices: tuple[str, ...] = ()
    # 選択肢を定義に書かず、使うときに取り出す場合の取り出し元。取り出した値は choices に入る。
    choices_from: ChoicesSource | None = None
    # 高速振り分けで選ばせる選択肢を、発話に出てきたものに限る正規表現（空なら限らない）。{choice} に選択肢が入る。
    spoken_as: str = ""
    max_length: int = 40
    minimum: int | None = None
    maximum: int | None = None

    def validate(self, value: object) -> str:
        """値を検証し、コマンドへ埋め込む文字列にして返す。"""
        if self.type == "enum":
            if not isinstance(value, str) or value not in self.choices:
                raise ToolError(f"{self.name} は {', '.join(self.choices)} のどれかで指定してください")
            return value
        if self.type == "integer":
            if isinstance(value, bool):
                raise ToolError(f"{self.name} は整数で指定してください")
            try:
                number = int(value if isinstance(value, (int, float, str)) else "")
            except (TypeError, ValueError) as exc:
                raise ToolError(f"{self.name} は整数で指定してください") from exc
            if (self.minimum is not None and number < self.minimum) or (
                self.maximum is not None and number > self.maximum
            ):
                raise ToolError(f"{self.name} は {self.minimum}〜{self.maximum} で指定してください")
            return str(number)
        if not isinstance(value, str) or not value.strip():
            raise ToolError(f"{self.name} は空でない文字列で指定してください")
        text = value.strip()
        if len(text) > self.max_length:
            raise ToolError(f"{self.name} は {self.max_length} 文字以内で指定してください")
        # 改行や制御文字は、引数として受け取らない（コマンドはシェルを通さないが、念のため）。
        if any(ord(ch) < 32 for ch in text):
            raise ToolError(f"{self.name} に制御文字は使えません")
        return text

    def for_utterance(self, text: str) -> ToolParam:
        """選択肢を、発話に出てきたものだけにして返す。

        LLM は、一覧にない名前を聞くと似た名前を選ぶことがある。取り違えると困る引数では、選ぶ前に外しておく。
        """
        if not self.spoken_as:
            return self
        spoken = tuple(choice for choice in self.choices if re.search(self.spoken_pattern(choice), text, re.IGNORECASE))
        return replace(self, choices=spoken)

    def spoken_pattern(self, choice: str) -> str:
        """選択肢1つが発話に出てきたかを見る正規表現を返す。"""
        return self.spoken_as.replace(CHOICE_PLACEHOLDER, re.escape(choice))

    def json_schema(self) -> JsonObject:
        """LLM の tools API に渡す JSON Schema を返す。"""
        if self.type == "enum":
            schema: JsonObject = {"type": "string", "enum": list(self.choices)}
        elif self.type == "integer":
            schema = {"type": "integer"}
            if self.minimum is not None:
                schema["minimum"] = self.minimum
            if self.maximum is not None:
                schema["maximum"] = self.maximum
        else:
            schema = {"type": "string", "maxLength": self.max_length}
        if self.description:
            schema["description"] = self.description
        return schema


@dataclass(frozen=True)
class ToolSpec:
    """ツール1つ分の定義。"""

    name: str
    description: str
    command: tuple[str, ...]
    reply: str
    source: Path
    params: tuple[ToolParam, ...] = ()
    safety: str = DEFAULT_SAFETY
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    undo: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str = ""
    examples: tuple[str, ...] = ()
    # 高速振り分けの候補にするための正規表現。すべてが発話のどこかに合うときだけ候補にする（空なら条件なし）。
    only_when: tuple[str, ...] = ()
    # 引数の値ごとの返事（reply の by で指定した enum 引数の値 → 文）。なければ reply を使う。
    reply_by: str = ""
    reply_map: tuple[tuple[str, str], ...] = ()

    @property
    def skill_dir(self) -> Path:
        """定義ファイルのあるフォルダ。コマンドの {skill_dir} に入る。"""
        return self.source.parent

    @property
    def has_all_choices(self) -> bool:
        """選択肢を取り出す引数に、すべて選択肢が入っているか。まだなら、値を選ばせることができない。"""
        return all(param.choices for param in self.params if param.choices_from is not None)

    def for_utterance(self, text: str) -> ToolSpec | None:
        """高速振り分けの候補として、発話に合う選択肢だけを持つ定義を返す。候補にしてはいけなければ None。"""
        if not all(re.search(pattern, text, re.IGNORECASE) for pattern in self.only_when):
            return None
        params = tuple(param.for_utterance(text) for param in self.params)
        if any(param.spoken_as and not param.choices for param in params):
            return None
        return replace(self, params=params)

    def working_directory(self, values: dict[str, str]) -> str:
        """コマンドを動かすフォルダを返す。指定がなければ、定義ファイルのあるフォルダ。"""
        return self.build_argv(values, (self.cwd,))[0] if self.cwd else str(self.skill_dir)

    def tool_schema(self) -> JsonObject:
        """ollama の tools API に渡す1ツール分の定義を返す。"""
        return {"type": "function", "function": self.function_schema()}

    def function_schema(self) -> JsonObject:
        """ツールの名前・説明・引数の定義を返す。tool_schema の function の中身。"""
        description = self.description
        if self.examples:
            description += "（例：" + "／".join(self.examples) + "）"
        return {
            "name": self.name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {param.name: param.json_schema() for param in self.params},
                "required": [param.name for param in self.params if param.required],
            },
        }

    def validate_args(self, args: Mapping[str, object] | None) -> dict[str, str]:
        """引数を検証し、コマンドへ埋め込む文字列の辞書を返す。知らない引数はエラーにする。"""
        args = dict(args or {})
        known = {param.name for param in self.params}
        unknown = set(args) - known
        if unknown:
            raise ToolError(f"未対応の引数です: {', '.join(sorted(unknown))}")
        values: dict[str, str] = {}
        for param in self.params:
            if param.name not in args or args[param.name] in (None, ""):
                if param.required:
                    raise ToolError(f"{param.name} が指定されていません")
                continue
            values[param.name] = param.validate(args[param.name])
        return values

    def build_argv(self, values: dict[str, str], command: tuple[str, ...] | None = None) -> list[str]:
        """コマンドの置き換えを埋めた引数リストを作る。値がない任意引数を含む要素は省く。"""
        fixed = {"python": sys.executable, "skill_dir": str(self.skill_dir), "argos_root": str(argos_root())}
        argv: list[str] = []
        for part in command or self.command:
            names = PLACEHOLDER_PATTERN.findall(part)
            if any(name not in fixed and name not in values for name in names):
                continue  # 任意引数が空なら、その要素ごと渡さない
            argv.append(PLACEHOLDER_PATTERN.sub(lambda m: fixed.get(m.group(1), values.get(m.group(1), "")), part))
        return argv

    def format_reply(self, values: dict[str, str], stdout: str = "") -> str:
        """読み上げる結果の文に引数を埋めて返す。値ごとの返事があればそれを使う。

        {stdout} は、コマンドの標準出力の最後の空でない行に置き換える（残り時間など、毎回変わる返事のため）。
        """
        text = dict(self.reply_map).get(values.get(self.reply_by, ""), self.reply) if self.reply_by else self.reply
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        filled = {**values, "stdout": lines[-1] if lines else ""}
        return PLACEHOLDER_PATTERN.sub(lambda m: filled.get(m.group(1), ""), text)


@dataclass
class ToolResult:
    """ツールを実行した結果。"""

    tool: str
    ok: bool
    reply: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    elapsed_ms: float = 0.0
    args: dict[str, str] = field(default_factory=dict)
