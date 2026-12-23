"""ツール置き場（router.yaml）の読み込み・引数の検証・実行。

高速振り分け（argos.router.fast_router）と、エージェント向けの `argos-tool` コマンドの両方が
このモジュールを通してツールを動かす。引数の検証、実行するコマンド、ログを1か所にそろえるため。

ツールは、標準スキル・個人スキル（`~/.config/argos/skills`）のフォルダの `router.yaml` と、
個人ツールの置き場（`~/.config/argos/router-tools/*.yaml`）に書く。ファイルの更新時刻を見て読み直すので、ツールを足しても ARGOS の再起動は要らない。
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from argos.extensions import personal_router_tools_dir, personal_skills_dir
from argos.json_types import JsonObject

log = logging.getLogger(__name__)

# ツール名は LLM の tools API にそのまま渡すため、英数字と _ だけにする。
TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
SAFETY_LEVELS = ("display", "confirm")
PARAM_TYPES = ("string", "integer", "enum")
MAX_STRING_LENGTH = 200
MAX_EXAMPLES = 5
DEFAULT_TIMEOUT_SECONDS = 15.0
# コマンドの中で使える置き換え。引数の名前と重ならないよう予約する。
RESERVED_PLACEHOLDERS = ("python", "skill_dir", "argos_root")
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class ToolError(Exception):
    """ツールの定義・引数・実行のいずれかが正しくないときの例外。"""


@dataclass(frozen=True)
class ToolParam:
    """ツールの引数1つ分の定義。"""

    name: str
    type: str
    description: str = ""
    required: bool = True
    choices: tuple[str, ...] = ()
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
    safety: str = "display"
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    undo: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str = ""
    examples: tuple[str, ...] = ()
    # 引数の値ごとの返事（reply の by で指定した enum 引数の値 → 文）。なければ reply を使う。
    reply_by: str = ""
    reply_map: tuple[tuple[str, str], ...] = ()

    @property
    def skill_dir(self) -> Path:
        """定義ファイルのあるフォルダ。コマンドの {skill_dir} に入る。"""
        return self.source.parent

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
        fixed = {"python": sys.executable, "skill_dir": str(self.skill_dir), "argos_root": str(_argos_root())}
        argv: list[str] = []
        for part in command or self.command:
            names = _PLACEHOLDER.findall(part)
            if any(name not in fixed and name not in values for name in names):
                continue  # 任意引数が空なら、その要素ごと渡さない
            argv.append(_PLACEHOLDER.sub(lambda m: fixed.get(m.group(1), values.get(m.group(1), "")), part))
        return argv

    def format_reply(self, values: dict[str, str], stdout: str = "") -> str:
        """読み上げる結果の文に引数を埋めて返す。値ごとの返事があればそれを使う。

        {stdout} は、コマンドの標準出力の最後の空でない行に置き換える（残り時間など、毎回変わる返事のため）。
        """
        text = dict(self.reply_map).get(values.get(self.reply_by, ""), self.reply) if self.reply_by else self.reply
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        filled = {**values, "stdout": lines[-1] if lines else ""}
        return _PLACEHOLDER.sub(lambda m: filled.get(m.group(1), ""), text)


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


def _argos_root() -> Path:
    """ARGOS のリポジトリの場所（src/argos の2つ上）を返す。"""
    return Path(__file__).resolve().parents[3]


def default_tool_dirs() -> tuple[Path, ...]:
    """ツール定義を探す既定の場所。標準スキル、個人スキル、個人ツールの順。

    同じ名前のツールは先に読んだ方を使い、後の方は誤りとして記録する。標準を先にするのは、
    個人の定義が知らないうちに標準のツールを置き換えないようにするため。置き換えたいときは
    config.yaml の extensions.overrides に名前を書く（ToolRegistry の overrides）。
    """
    return (_argos_root() / "skills", personal_skills_dir(), personal_router_tools_dir())


def _trusted(path: Path) -> bool:
    """自分が持ち主で、他人が書き換えられないファイルだけを信頼する（コマンドを実行する設定のため）。"""
    try:
        info = path.stat()
    except OSError:
        return False
    if info.st_uid != os.getuid():
        log.warning("持ち主が違うため、ツール定義を読みません: %s", path)
        return False
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        log.warning("他人が書き換えられるため、ツール定義を読みません: %s", path)
        return False
    return True


def _definition_files(dirs: tuple[Path, ...]) -> list[Path]:
    """置き場からツール定義のファイルを集める。スキルは */router.yaml、追加の置き場は *.yaml。"""
    files: list[Path] = []
    for directory in dirs:
        if not directory.is_dir():
            continue
        files.extend(sorted(directory.glob("*/router.yaml")))
        files.extend(sorted(path for path in directory.glob("*.yaml") if path.name != "router.yaml"))
    return files


def _str_tuple(value: object, field_name: str) -> tuple[str, ...]:
    """文字列の配列を検証してタプルにする。"""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ToolError(f"{field_name} は文字列の配列で指定してください")
    return tuple(value)


def _parse_param(name: str, raw: object) -> ToolParam:
    """引数1つ分の定義を検証する。"""
    if not TOOL_NAME_PATTERN.match(name) or name in RESERVED_PLACEHOLDERS:
        raise ToolError(f"引数名が使えません: {name}")
    if not isinstance(raw, dict):
        raise ToolError(f"引数 {name} の定義はテーブルで指定してください")
    kind = raw.get("type", "string")
    if kind not in PARAM_TYPES:
        raise ToolError(f"引数 {name} の type は {', '.join(PARAM_TYPES)} のどれかです")
    choices = _str_tuple(raw.get("choices"), f"引数 {name} の choices")
    if kind == "enum" and not choices:
        raise ToolError(f"引数 {name} は enum なので choices が必要です")
    max_length = raw.get("max_length", 40)
    if type(max_length) is not int or not 1 <= max_length <= MAX_STRING_LENGTH:
        raise ToolError(f"引数 {name} の max_length は1〜{MAX_STRING_LENGTH}です")
    minimum, maximum = raw.get("minimum"), raw.get("maximum")
    for bound in (minimum, maximum):
        if bound is not None and type(bound) is not int:
            raise ToolError(f"引数 {name} の minimum・maximum は整数です")
    return ToolParam(
        name=name,
        type=kind,
        description=str(raw.get("description", "")),
        required=bool(raw.get("required", True)),
        choices=choices,
        max_length=max_length,
        minimum=minimum,
        maximum=maximum,
    )


TOOL_KEYS = frozenset({
    "name", "description", "params", "command", "reply", "safety", "timeout_seconds", "undo", "env", "cwd", "examples",
})
MAX_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class _ReplySpec:
    """返事の決まり。reply_by の引数の値ごとに reply_map の文を使い、合わなければ text を使う。"""

    text: str
    reply_by: str = ""
    reply_map: tuple[tuple[str, str], ...] = ()


def parse_tool(raw: object, source: Path) -> ToolSpec:
    """ツール1つ分の定義を検証して ToolSpec にする。"""
    if not isinstance(raw, dict):
        raise ToolError("ツールの定義はテーブルで指定してください")
    extra = set(raw) - TOOL_KEYS
    if extra:
        raise ToolError(f"未対応の項目があります: {', '.join(sorted(extra))}")
    name = _tool_name(raw.get("name", ""))
    description = raw.get("description", "")
    if not isinstance(description, str) or not description.strip():
        raise ToolError(f"{name}: description が必要です")
    params = _parse_params(name, raw.get("params") or {})
    reply = _parse_reply(name, raw.get("reply", ""), params)
    command = _str_tuple(raw.get("command"), f"{name}: command")
    if not command:
        raise ToolError(f"{name}: command が必要です")
    undo = _str_tuple(raw.get("undo"), f"{name}: undo")
    _check_placeholders(name, (*command, *undo), reply, params)
    return ToolSpec(
        name=name,
        description=description.strip(),
        command=command,
        reply=reply.text,
        source=source,
        params=params,
        safety=_safety(name, raw.get("safety", "display")),
        timeout_seconds=_timeout_seconds(name, raw.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)),
        undo=undo,
        env=_env(name, raw.get("env") or {}),
        cwd=_cwd(name, raw.get("cwd", "")),
        examples=_examples(name, raw.get("examples")),
        reply_by=reply.reply_by,
        reply_map=reply.reply_map,
    )


def _tool_name(name: object) -> str:
    """ツール名が英小文字・数字・_ だけでできているかを確かめる。"""
    if not isinstance(name, str) or not TOOL_NAME_PATTERN.match(name):
        raise ToolError(f"ツール名は英小文字・数字・_ で、英小文字から始めてください: {name!r}")
    return name


def _parse_params(name: str, params_raw: object) -> tuple[ToolParam, ...]:
    """引数の定義を読み取る。"""
    if not isinstance(params_raw, dict):
        raise ToolError(f"{name}: params はテーブルで指定してください")
    return tuple(_parse_param(str(key), value) for key, value in params_raw.items())


def _parse_reply(name: str, reply: object, params: tuple[ToolParam, ...]) -> _ReplySpec:
    """返事の決まりを読み取る。文字列ならそのまま、テーブルなら enum の引数の値ごとの文にする。"""
    if isinstance(reply, dict):
        return _parse_reply_table(name, dict(reply), params)
    if not isinstance(reply, str) or not reply.strip():
        raise ToolError(f"{name}: reply が必要です")
    return _ReplySpec(reply.strip())


def _parse_reply_table(name: str, reply: dict[object, object], params: tuple[ToolParam, ...]) -> _ReplySpec:
    """reply: {by: <enum引数>, <値>: <文>, ..., default: <文>} の形を読み取る。"""
    reply_by = str(reply.pop("by", ""))
    target = next((param for param in params if param.name == reply_by and param.type == "enum"), None)
    if target is None:
        raise ToolError(f"{name}: reply の by には enum の引数名を書いてください")
    texts: dict[str, str] = {}
    for key, value in reply.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            raise ToolError(f"{name}: reply の値は文字列で書いてください")
        texts[key] = value
    missing = [choice for choice in target.choices if choice not in texts] if "default" not in texts else []
    if missing:
        raise ToolError(f"{name}: reply に {', '.join(missing)} の文か default が必要です")
    reply_map = tuple((key, value.strip()) for key, value in texts.items() if key != "default")
    # enum の choices は空にできないので、default がなければ reply_map は必ず1つ以上ある
    default = texts.get("default", reply_map[0][1] if reply_map else "")
    return _ReplySpec(default.strip(), reply_by, reply_map)


def _check_placeholders(name: str, command_parts: tuple[str, ...], reply: _ReplySpec, params: tuple[ToolParam, ...]) -> None:
    """コマンドと返事の置き換えが、知っている名前だけかを確かめる。{stdout} は返事の中だけで使える。"""
    known = set(RESERVED_PLACEHOLDERS) | {param.name for param in params}
    reply_texts = (reply.text, *(text for _, text in reply.reply_map))
    checks = [(part, known) for part in command_parts] + [(part, known | {"stdout"}) for part in reply_texts]
    for part, allowed in checks:
        for placeholder in _PLACEHOLDER.findall(part):
            if placeholder not in allowed:
                raise ToolError(f"{name}: 知らない置き換え {{{placeholder}}} があります")


def _safety(name: str, safety: object) -> str:
    """安全の段階が決まった値のどれかかを確かめる。"""
    if not isinstance(safety, str) or safety not in SAFETY_LEVELS:
        raise ToolError(f"{name}: safety は {', '.join(SAFETY_LEVELS)} のどれかです")
    return safety


def _timeout_seconds(name: str, timeout: object) -> float:
    """待ち時間が0より大きく上限以下の数かを確かめる。"""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < float(timeout) <= MAX_TIMEOUT_SECONDS:
        raise ToolError(f"{name}: timeout_seconds は0より大きく{MAX_TIMEOUT_SECONDS}以下です")
    return float(timeout)


def _env(name: str, env_raw: object) -> tuple[tuple[str, str], ...]:
    """環境変数が文字列どうしのテーブルかを確かめ、名前の順に並べて返す。"""
    if not isinstance(env_raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env_raw.items()):
        raise ToolError(f"{name}: env は文字列のテーブルで指定してください")
    return tuple(sorted(env_raw.items()))


def _cwd(name: str, cwd: object) -> str:
    """作業フォルダが文字列かを確かめる。"""
    if not isinstance(cwd, str):
        raise ToolError(f"{name}: cwd は文字列です")
    return cwd


def _examples(name: str, raw: object) -> tuple[str, ...]:
    """発話の例が上限の数以内かを確かめる。"""
    examples = _str_tuple(raw, f"{name}: examples")
    if len(examples) > MAX_EXAMPLES:
        raise ToolError(f"{name}: examples は{MAX_EXAMPLES}個までです")
    return examples


def load_file(path: Path) -> list[ToolSpec]:
    """1つの定義ファイルを読み、ツールの一覧を返す。正しくなければ ToolError。"""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ToolError(f"読み込めません: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        raise ToolError("tools: にツールの配列を書いてください")
    return [parse_tool(item, path) for item in data["tools"]]


@dataclass
class _LoadedTools:
    """定義ファイルを順に読んで組み立てるツール一覧と、読み飛ばし・置き換えの記録。"""

    overrides: frozenset[str]
    tools: dict[str, ToolSpec] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    # 置き換えたツール名 → 置き換えられた（先に読んだ）定義ファイル
    replaced: dict[str, Path] = field(default_factory=dict)

    def add_file(self, path: Path) -> None:
        """定義ファイル1つを読み、ツールを足す。読めなければ誤りとして記録する。"""
        if not _trusted(path):
            self.errors[str(path)] = "持ち主または書き込み権限が安全でないため読みません"
            return
        try:
            specs = load_file(path)
        except ToolError as exc:
            self.errors[str(path)] = str(exc)
            log.warning("ツール定義を読み飛ばします: %s: %s", path, exc)
            return
        for spec in specs:
            self.add_spec(spec, path)

    def add_spec(self, spec: ToolSpec, path: Path) -> None:
        """ツールを1つ足す。同じ名前は、置き換えを許した名前で1回目のときだけ後の方を使う。"""
        existing = self.tools.get(spec.name)
        if existing is None:
            self.tools[spec.name] = spec
            return
        if spec.name in self.overrides and spec.name not in self.replaced:
            self.replaced[spec.name] = existing.source
            self.tools[spec.name] = spec
            log.info("ツール %s を %s の定義で置き換えます", spec.name, path)
            return
        self.errors[str(path)] = f"ツール名 {spec.name} が {existing.source} と重複しています"
        log.warning("ツール名が重複しています: %s (%s)", spec.name, path)

    def report_unused_overrides(self) -> None:
        """置き換えを許したのに置き換えなかった名前を、理由とともに記録する。"""
        for name in sorted(self.overrides - set(self.replaced)):
            reason = "置き換える個人のツールがないため、標準のまま使います" if name in self.tools else "その名前のツールがありません"
            self.errors[f"extensions.overrides の {name}"] = reason


class ToolRegistry:
    """ツール定義を置き場から読み、更新されたら読み直す。"""

    def __init__(self, dirs: tuple[Path, ...] | None = None, overrides: tuple[str, ...] = ()) -> None:
        """探す場所と、後から読んだ定義で置き換えてよいツール名を受け取る。場所の省略時は既定の置き場。"""
        self._dirs = tuple(dirs) if dirs is not None else default_tool_dirs()
        self._overrides = frozenset(overrides)
        self._lock = threading.Lock()
        self._stamp: tuple[tuple[str, float, int], ...] | None = None
        self._tools: dict[str, ToolSpec] = {}
        self.errors: dict[str, str] = {}
        self.replaced: dict[str, Path] = {}

    def _current_stamp(self, files: list[Path]) -> tuple[tuple[str, float, int], ...]:
        """ファイルの一覧と更新時刻・大きさ。変わったら読み直す。"""
        stamp = []
        for path in files:
            try:
                info = path.stat()
            except OSError:
                continue
            stamp.append((str(path), info.st_mtime, info.st_size))
        return tuple(stamp)

    def tools(self) -> dict[str, ToolSpec]:
        """いま使えるツールを名前で引ける辞書で返す。必要なら読み直す。"""
        files = _definition_files(self._dirs)
        stamp = self._current_stamp(files)
        with self._lock:
            if stamp == self._stamp:
                return dict(self._tools)
            loaded = _LoadedTools(self._overrides)
            for path in files:
                loaded.add_file(path)
            loaded.report_unused_overrides()
            self._tools, self.errors, self.replaced, self._stamp = loaded.tools, loaded.errors, loaded.replaced, stamp
            log.info("ツール定義を読み込みました: %d個（読み飛ばし %d件）", len(loaded.tools), len(loaded.errors))
            return dict(loaded.tools)

    def get(self, name: str) -> ToolSpec:
        """名前でツールを返す。なければ ToolError。"""
        spec = self.tools().get(name)
        if spec is None:
            raise ToolError(f"ツールがありません: {name}")
        return spec

    def run(self, name: str, args: Mapping[str, object] | None = None, *, undo: bool = False) -> ToolResult:
        """ツールを検証して実行する。undo=True なら元に戻すコマンドを実行する。"""
        spec = self.get(name)
        values = spec.validate_args(args)
        command = spec.undo if undo else spec.command
        if not command:
            raise ToolError(f"{name} には元に戻すコマンドがありません")
        argv = spec.build_argv(values, command)
        env = {**os.environ, **dict(spec.env)}
        cwd = spec.build_argv(values, (spec.cwd,))[0] if spec.cwd else str(spec.skill_dir)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=spec.timeout_seconds, check=False
            )
        except subprocess.TimeoutExpired:
            elapsed = (time.monotonic() - started) * 1000
            log.warning("ツールが時間内に終わりませんでした: %s (%.0fms)", name, elapsed)
            return ToolResult(name, False, "", None, elapsed_ms=elapsed, args=values)
        except OSError as exc:
            log.warning("ツールを起動できませんでした: %s: %s", name, exc)
            return ToolResult(name, False, "", None, stderr=str(exc), args=values)
        elapsed = (time.monotonic() - started) * 1000
        ok = proc.returncode == 0
        log.info("ツール実行: %s %s 結果=%s (%.0fms)", name, json.dumps(values, ensure_ascii=False),
                 "成功" if ok else f"失敗({proc.returncode})", elapsed)
        return ToolResult(
            name, ok, spec.format_reply(values, proc.stdout) if ok and not undo else "", proc.returncode,
            stdout=proc.stdout[-2000:], stderr=proc.stderr[-2000:], elapsed_ms=elapsed, args=values,
        )
