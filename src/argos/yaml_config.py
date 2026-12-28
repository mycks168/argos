"""階層化したconfig.yamlを既存設定名へ変換する。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import yaml
from typing_extensions import override

# YAML の表1つ。値は文字列・数値・真偽値・配列・入れ子の表のどれか。
YamlTable = dict[str, object]


class _IndentedSafeDumper(yaml.SafeDumper):
    """配列も親キーの下へインデントして読みやすく出力する。"""

    @override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        """ブロック形式の配列でインデント省略を無効にする。"""
        super().increase_indent(flow, False)


SECTION_PREFIXES = {
    "agent": "ARGOS_AGENT_",
    "agents.codex": "ARGOS_CODEX_",
    "agents.antigravity": "ARGOS_ANTIGRAVITY_",
    "agents.claude": "ARGOS_CLAUDE_",
    "agents.hermes": "ARGOS_HERMES_",
    "dashboard": "ARGOS_DASHBOARD_",
    "location": "ARGOS_LOCATION_",
    "location.remote": "ARGOS_REMOTE_LOCATION_",
    "audio": "AUDIO_",
    "lcd": "ARGOS_LCD_",
    "wakeword": "ARGOS_WAKEWORD_",
    "auth": "ARGOS_AUTH_",
    "greeting": "ARGOS_GREETING_",
    "startup": "ARGOS_STARTUP_",
    "runner": "ARGOS_AGENT_RUNNER_",
    "remote_argos": "ARGOS_REMOTE_ARGOS_",
    "conversation_history": "ARGOS_CONVERSATION_HISTORY_",
    "conversation_memory": "ARGOS_CONVERSATION_MEMORY_",
    "stt": "STT_GATEWAY_",
    "tts": "TTS_FILTER_",
    "voicevox": "VOICEVOX_",
    "kokoro": "ARGOS_KOKORO_",
    "whisper": "ARGOS_WHISPER_",
    "notice": "ARGOS_NOTICE_",
    "notice.android": "ARGOS_NOTICE_ANDROID_",
    "window_layout": "ARGOS_WINDOW_LAYOUT_",
    "router": "ARGOS_ROUTER_",
    "android": "ARGOS_ANDROID_",
}

LIST_MAPPINGS = {
    ("audio", "input_devices"): ("AUDIO_INPUT_DEVICES", ";"),
    ("audio", "yield_to_apps"): ("AUDIO_YIELD_TO_APPS", ","),
    ("wakeword", "aliases"): ("ARGOS_WAKEWORD_ALIASES", ","),
    ("router", "tool_dirs"): ("ARGOS_ROUTER_TOOL_DIRS", ";"),
    ("extensions", "overrides"): ("ARGOS_EXTENSIONS_OVERRIDES", ";"),
    ("agent", "progress_start_phrases"): ("ARGOS_AGENT_PROGRESS_START_PHRASES", ";"),
    ("agent", "progress_wait_phrases"): ("ARGOS_AGENT_PROGRESS_WAIT_PHRASES", ";"),
    ("stt", "backchannel_phrases"): ("STT_GATEWAY_BACKCHANNEL_PHRASES", ";"),
    ("agents.codex", "extra_args"): ("ARGOS_CODEX_EXTRA_ARGS", " "),
    ("agents.antigravity", "extra_args"): ("ARGOS_ANTIGRAVITY_EXTRA_ARGS", " "),
    ("agents.hermes", "extra_args"): ("ARGOS_HERMES_EXTRA_ARGS", " "),
}

# 配列やテーブルを、そのままJSONにして渡す項目。
JSON_MAPPINGS = {
    ("ptt", "devices"): "ARGOS_PTT_DEVICES_JSON",
    ("notice.android", "apps"): "ARGOS_NOTICE_ANDROID_APPS_JSON",
    ("notice.android", "mute"): "ARGOS_NOTICE_ANDROID_MUTE_JSON",
}

EXACT_MAPPINGS = {
    ("audio", "state_path"): "ARGOS_AUDIO_STATE_PATH",
    ("audio", "listen_mode"): "ARGOS_LISTEN_MODE",
    ("audio", "silence_rms_threshold"): "SILENCE_RMS_THRESHOLD",
    ("ptt", "gpio"): "ARGOS_PTT_GPIO",
    ("ptt", "bluetooth_mac"): "ARGOS_PTT_BLUETOOTH_MAC",
    ("ptt", "knob_device"): "ARGOS_PTT_KNOB_DEVICE",
    ("ptt", "double_click_max_press_seconds"): "ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS",
    ("ptt", "double_click_max_gap_seconds"): "ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS",
    ("tts", "delimiters"): "ARGOS_TTS_DELIMITERS",
    ("tts.cache", "enabled"): "ARGOS_TTS_CACHE_ENABLED",
    ("tts.cache", "max_chars"): "ARGOS_TTS_CACHE_MAX_CHARS",
    ("tts.cache", "max_size_mb"): "ARGOS_TTS_CACHE_MAX_SIZE_MB",
    ("tts.cache", "dir"): "ARGOS_TTS_CACHE_DIR",
    ("network", "wifi_status_refresh_seconds"): "ARGOS_WIFI_STATUS_REFRESH_SECONDS",
    ("dashboard", "camera_snapshot_path"): "ARGOS_CAMERA_SNAPSHOT_PATH",
    ("runtime", "dry_run"): "DRY_RUN",
    ("location", "osrm_url"): "OSRM_URL",
}


def default_config_path() -> Path:
    """環境変数またはカレントディレクトリから設定ファイルを返す。"""
    return Path(os.environ.get("ARGOS_CONFIG_FILE", "config.yaml")).expanduser()


def project_config_path() -> Path:
    """環境変数、なければ ARGOS のフォルダ（src/argos の2つ上）の設定ファイルを返す。

    エージェントが呼ぶコマンドは、作業フォルダが ARGOS のフォルダとは限らないため、こちらを使う。
    """
    configured = os.environ.get("ARGOS_CONFIG_FILE")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[2] / "config.yaml"


def project_environment() -> dict[str, str]:
    """ARGOS のフォルダの config.yaml の設定に、空でない環境変数を重ねて返す。

    スキルのスクリプトとエージェント向けのコマンドは、ARGOS 本体・argos-tool・systemd・エージェントの
    どこから呼ばれても同じ設定で動くよう、設定をこれで得る。空の環境変数は、古い .env の空欄が
    config.yaml の設定を打ち消さないよう無視する。

    Raises:
        ValueError: 設定ファイルを読めないとき。ファイルの場所を含める。
    """
    config_path = project_config_path()
    try:
        values = load_yaml_environment(config_path)
    except ValueError as exc:
        raise ValueError(f"{config_path}: {exc}") from exc
    values.update({name: value for name, value in os.environ.items() if value.strip()})
    return values


def project_config() -> YamlTable:
    """ARGOS のフォルダの config.yaml を、書かれたままの形で返す。ファイルがなければ空。

    Raises:
        ValueError: 設定ファイルを読めないとき。
    """
    return _read_yaml_root(project_config_path())


def load_yaml_environment(path: Path | None = None) -> dict[str, str]:
    """YAML設定を既存環境変数名の辞書へ変換する。"""
    data = _read_yaml_root(path or default_config_path())
    values: dict[str, str] = {}
    environment = data.get("environment", {})
    if isinstance(environment, dict):
        values.update({str(name): _stringify(value) for name, value in environment.items()})
    _load_section_values(data, values)
    _load_exact_values(data, values)
    _load_agent_slots(data, values)
    _load_named_commands(data, values)
    _load_list_values(data, values)
    _load_json_values(data, values)
    return values


def _read_yaml_root(config_path: Path) -> YamlTable:
    """config.yaml を読み、ルートのマッピングを返す。ファイルがなければ空にする。"""
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"config.yamlを読み込めません: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("config.yamlのルートはマッピングで指定してください")
    return data


def _load_section_values(data: YamlTable, values: dict[str, str]) -> None:
    """各分野の単純な値を、分野ごとの接頭辞を付けた環境変数名で読み込む。"""
    for section, prefix in SECTION_PREFIXES.items():
        table = _nested_table(data, section)
        if not isinstance(table, dict):
            continue
        for key, value in table.items():
            # 表や配列、個別に対応付けた項目は、専用の読み込みで扱う
            if isinstance(value, (dict, list)) or (section, str(key)) in EXACT_MAPPINGS:
                continue
            values[prefix + str(key).upper()] = _stringify(value)


USAGE_COMMAND_PREFIX = "ARGOS_AGENT_USAGE_COMMAND_"
# ARGOS_AGENT_SLOT_<n> の「名前,種類,作業フォルダ,話者,モデル」のうち、名前より後ろの並び
NUMBERED_SLOT_FIELDS = (("provider", 1), ("cwd", 2), ("voicevox_speaker", 3), ("model", 4))


def _pop_agent_slots(remaining: dict[str, str]) -> list[YamlTable]:
    """スロットの環境変数（JSON・番号付き・リモート）を取り出し、YAML のスロット一覧にする。"""
    unified = remaining.pop("ARGOS_AGENT_SLOTS_JSON", "").strip()
    if unified:
        slots = [item for item in _json_array(unified, "ARGOS_AGENT_SLOTS_JSON") if isinstance(item, dict)]
    else:
        slots = _pop_numbered_slots(remaining)
    remote = remaining.pop("ARGOS_REMOTE_ARGOS_SLOTS", "").strip()
    if remote:
        slots.extend({"type": "remote", **item} for item in _json_array(remote, "ARGOS_REMOTE_ARGOS_SLOTS") if isinstance(item, dict))
    return slots


def _json_array(raw: str, name: str) -> list[object]:
    """環境変数の JSON 配列を読む。配列でなければ、変数名を含めて入力エラーにする。"""
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError(f"{name}はJSON配列で指定してください")
    return payload


def _pop_numbered_slots(remaining: dict[str, str]) -> list[YamlTable]:
    """ARGOS_AGENT_SLOT_1 から順に、番号が途切れるまでスロットを取り出す。"""
    slots: list[YamlTable] = []
    index = 1
    while raw := remaining.pop(f"ARGOS_AGENT_SLOT_{index}", ""):
        parts = [part.strip() for part in raw.split(",", len(NUMBERED_SLOT_FIELDS))]
        slot: YamlTable = {"type": "local", "name": parts[0]}
        slot.update({key: _typed_value(parts[position]) for key, position in NUMBERED_SLOT_FIELDS if len(parts) > position and parts[position]})
        slots.append(slot)
        index += 1
    return slots


def _move_mapped_values(data: YamlTable, remaining: dict[str, str]) -> None:
    """個別に対応付けた値・JSON の値・区切りの一覧を、決まった場所へ移す。"""
    for (section, key), name in EXACT_MAPPINGS.items():
        if name in remaining:
            _ensure_table(data, section)[key] = _typed_value(remaining.pop(name))
    for (section, key), name in JSON_MAPPINGS.items():
        if name in remaining:
            _ensure_table(data, section)[key] = json.loads(remaining.pop(name))
    for (section, key), (name, separator) in LIST_MAPPINGS.items():
        if name in remaining:
            _ensure_table(data, section)[key] = [part for part in remaining.pop(name).split(separator) if part]


def _move_prefixed_values(data: YamlTable, remaining: dict[str, str]) -> None:
    """分野の接頭辞を持つ値を、その分野の表へ移す。長い接頭辞から当てて、取り違えを防ぐ。"""
    for section, prefix in sorted(SECTION_PREFIXES.items(), key=lambda item: len(item[1]), reverse=True):
        table = _ensure_table(data, section)
        for name in [name for name in remaining if name.startswith(prefix)]:
            key = name[len(prefix) :].lower()
            # スロットと利用状況のコマンドは、専用の取り出しで扱う
            if key and not key.startswith(("slot_", "usage_command_")):
                table[key] = _typed_value(remaining.pop(name))
        if not table:
            _remove_empty_table(data, section)


def _pop_usage_commands(remaining: dict[str, str]) -> YamlTable:
    """エージェントごとの利用状況のコマンドを取り出す。"""
    names = [name for name in remaining if name.startswith(USAGE_COMMAND_PREFIX)]
    return {name.removeprefix(USAGE_COMMAND_PREFIX).lower(): _typed_value(remaining.pop(name)) for name in names}


def apply_yaml_environment(path: Path | None, process_environment: set[str]) -> dict[str, str]:
    """実プロセス環境を上書きせずYAML値をos.environへ反映する。"""
    values = load_yaml_environment(path)
    for name, value in values.items():
        if name not in process_environment:
            os.environ[name] = value
    return values


def write_yaml_from_environment(values: dict[str, str], path: Path) -> None:
    """旧env値を階層YAMLへ変換し、未知の値も失わず保存する。"""
    data: YamlTable = {}
    remaining = dict(values)
    slots = _pop_agent_slots(remaining)
    if slots:
        _ensure_table(data, "agent")["slots"] = slots
    _move_mapped_values(data, remaining)
    _move_prefixed_values(data, remaining)
    usage_commands = _pop_usage_commands(remaining)
    if usage_commands:
        _ensure_table(data, "agent")["usage_commands"] = usage_commands
    if remaining:
        data["environment"] = dict(sorted(remaining.items()))
    path.write_text(
        yaml.dump(
            data,
            Dumper=_IndentedSafeDumper,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)


def _load_agent_slots(data: YamlTable, values: dict[str, str]) -> None:
    """agent.slotsを順序を保った共通スロット設定へ変換する。"""
    agent = data.get("agent", {})
    slots = agent.get("slots", []) if isinstance(agent, dict) else []
    if not isinstance(slots, list):
        raise ValueError("agent.slotsは配列で指定してください")
    normalized: list[YamlTable] = []
    for slot in slots:
        if not isinstance(slot, dict):
            raise ValueError("agent.slotsの各要素はテーブルで指定してください")
        name = str(slot.get("name", "")).strip()
        if not name:
            raise ValueError("agent.slotsにはnameが必要です")
        item = {str(key): value for key, value in slot.items()}
        item["name"] = name
        normalized.append(item)
    if normalized:
        values["ARGOS_AGENT_SLOTS_JSON"] = json.dumps(normalized, ensure_ascii=False)


def _load_exact_values(data: YamlTable, values: dict[str, str]) -> None:
    """接頭辞だけでは表現できないYAML項目を既存設定名へ変換する。"""
    for (section, key), name in EXACT_MAPPINGS.items():
        table = _nested_table(data, section)
        if isinstance(table, dict) and key in table:
            values[name] = _stringify(table[key])


def _load_named_commands(data: YamlTable, values: dict[str, str]) -> None:
    """provider別利用枠コマンドを環境変数へ変換する。"""
    agent = data.get("agent", {})
    commands = agent.get("usage_commands", {}) if isinstance(agent, dict) else {}
    if isinstance(commands, dict):
        for provider, command in commands.items():
            values[f"ARGOS_AGENT_USAGE_COMMAND_{str(provider).upper()}"] = _stringify(command)


def _load_list_values(data: YamlTable, values: dict[str, str]) -> None:
    """YAML配列で表現する主要な複数値設定を変換する。"""
    for (section, key), (name, separator) in LIST_MAPPINGS.items():
        table = _nested_table(data, section)
        value = table.get(key) if isinstance(table, dict) else None
        if isinstance(value, list):
            values[name] = separator.join(_stringify(item) for item in value)


def _load_json_values(data: YamlTable, values: dict[str, str]) -> None:
    """YAMLの配列やテーブルを、JSONの文字列にして既存設定名へ変換する。"""
    for (section, key), name in JSON_MAPPINGS.items():
        table = _nested_table(data, section)
        if isinstance(table, dict) and key in table and table[key] is not None:
            values[name] = json.dumps(table[key], ensure_ascii=False)


def _nested_table(data: YamlTable, dotted: str) -> object:
    """ドット区切りのテーブルを辿る。"""
    current: object = data
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _stringify(value: object) -> str:
    """YAML値を既存設定ローダーが扱える文字列へ変換する。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def _typed_value(value: str) -> str | int | float | bool:
    """env文字列を安全な範囲でYAMLの型へ変換する。"""
    lowered = value.strip().lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if value.strip() and value.strip() == value:
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                pass
    return value


def _ensure_table(data: YamlTable, dotted: str) -> YamlTable:
    """書込用のネストしたテーブルを返す。"""
    current = data
    for part in dotted.split("."):
        child = current.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(f"{dotted}をテーブルとして作成できません")
        current = child
    return current


def _remove_empty_table(data: YamlTable, dotted: str) -> None:
    """空の末端テーブルを削除する。"""
    parts = dotted.split(".")
    current: YamlTable = data
    parents: list[tuple[YamlTable, str]] = []
    for part in parts:
        child = current.get(part)
        if not isinstance(child, dict):
            return
        parents.append((current, part))
        current = child
    for parent, key in reversed(parents):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            del parent[key]
        else:
            break
