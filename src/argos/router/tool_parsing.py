"""router.yaml に書いたツールの定義を読み、書き方を確かめてツールの型にする。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from argos.router.tool_spec import (
    CHOICE_PLACEHOLDER,
    DEFAULT_SAFETY,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_EXAMPLES,
    MAX_STRING_LENGTH,
    PARAM_TYPES,
    PLACEHOLDER_PATTERN,
    RESERVED_PLACEHOLDERS,
    SAFETY_LEVELS,
    TOOL_NAME_PATTERN,
    ChoicesSource,
    ToolError,
    ToolParam,
    ToolSpec,
)


def _str_tuple(value: object, field_name: str) -> tuple[str, ...]:
    """文字列の配列を検証してタプルにする。"""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ToolError(f"{field_name} は文字列の配列で指定してください")
    return tuple(value)


# agent.slots[].name のような、設定の項目の場所。[] は配列の要素を順に見る。
CONFIG_PATH_PATTERN = re.compile(r"[a-z_]+(\[\])?(\.[a-z_]+(\[\])?)*")
# 選択肢は LLM へ送り、読み上げにも使うので、秘密が入っていそうな項目は取り出させない。
SECRET_CONFIG_PATTERN = re.compile(r"token|key|password|secret|credential|auth")
MIN_REFRESH_SECONDS = 10


def _parse_choices_source(name: str, raw: object) -> ChoicesSource | None:
    """選択肢の取り出し元（choices_from）を検証する。書いていなければ None。"""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) not in ({"config"}, {"command"}, {"command", "refresh_seconds"}):
        raise ToolError(f"引数 {name} の choices_from は、config か command（と refresh_seconds）で指定してください")
    if "config" in raw:
        path = raw["config"]
        if not isinstance(path, str) or not CONFIG_PATH_PATTERN.fullmatch(path):
            raise ToolError(f"引数 {name} の choices_from の config は agent.slots[].name の形で指定してください")
        if SECRET_CONFIG_PATTERN.search(path):
            raise ToolError(f"引数 {name} の choices_from では、秘密の設定を取り出せません: {path}")
        return ChoicesSource(config=path)
    command = _str_tuple(raw["command"], f"引数 {name} の choices_from の command")
    if not command:
        raise ToolError(f"引数 {name} の choices_from の command が空です")
    refresh = raw.get("refresh_seconds", ChoicesSource.refresh_seconds)
    if isinstance(refresh, bool) or not isinstance(refresh, (int, float)) or refresh < MIN_REFRESH_SECONDS:
        raise ToolError(f"引数 {name} の refresh_seconds は{MIN_REFRESH_SECONDS}以上です")
    return ChoicesSource(command=command, refresh_seconds=float(refresh))


def _parse_spoken_as(name: str, raw: dict[object, object]) -> str:
    """選択肢を発話に出てきたものに限る正規表現（spoken_as）を検証する。書いていなければ空。"""
    pattern = raw.get("spoken_as", "")
    if pattern == "":
        return ""
    if raw.get("type") != "enum" or not raw.get("required", True):
        raise ToolError(f"引数 {name} の spoken_as は、必須の enum でだけ使えます")
    if not isinstance(pattern, str) or CHOICE_PLACEHOLDER not in pattern:
        raise ToolError(f"引数 {name} の spoken_as には {CHOICE_PLACEHOLDER} が必要です")
    try:
        re.compile(pattern.replace(CHOICE_PLACEHOLDER, "x"))
    except re.error as exc:
        raise ToolError(f"引数 {name} の spoken_as の正規表現が正しくありません: {pattern}（{exc}）") from exc
    return pattern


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
    choices_from = _parse_choices_source(name, raw.get("choices_from"))
    if choices_from is not None and (kind != "enum" or choices):
        raise ToolError(f"引数 {name} の choices_from は、choices を書かない enum でだけ使えます")
    if kind == "enum" and not choices and choices_from is None:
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
        choices_from=choices_from,
        spoken_as=_parse_spoken_as(name, raw),
        max_length=max_length,
        minimum=minimum,
        maximum=maximum,
    )


TOOL_KEYS = frozenset({
    "name", "description", "params", "command", "reply", "safety", "timeout_seconds", "undo", "env", "cwd", "examples",
    "only_when",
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
    for param in params:
        if param.choices_from is not None:
            _check_placeholders(name, param.choices_from.command, _ReplySpec(""), ())
    return ToolSpec(
        name=name,
        description=description.strip(),
        command=command,
        reply=reply.text,
        source=source,
        params=params,
        safety=_safety(name, raw.get("safety", DEFAULT_SAFETY)),
        timeout_seconds=_timeout_seconds(name, raw.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)),
        undo=undo,
        env=_env(name, raw.get("env") or {}),
        cwd=_cwd(name, raw.get("cwd", "")),
        examples=_examples(name, raw.get("examples")),
        only_when=_only_when(name, raw.get("only_when")),
        reply_by=reply.reply_by,
        reply_map=reply.reply_map,
    )


def _only_when(name: str, value: object) -> tuple[str, ...]:
    """高速振り分けの候補にする条件を読み取り、正規表現として正しいかを確かめる。"""
    patterns = _str_tuple(value, f"{name}: only_when")
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ToolError(f"{name}: only_when の正規表現が正しくありません: {pattern}（{exc}）") from exc
    return patterns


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
        for placeholder in PLACEHOLDER_PATTERN.findall(part):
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
