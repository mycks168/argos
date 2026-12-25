"""初心者向け設定画面で扱うconfig.yamlの読み書き。"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

from argos.services.dashboard.settings_catalog import (
    SECTION_LABELS,
    SettingsTable,
)
from argos.services.dashboard.settings_form_fields import flatten_config, make_field
from argos.services.dashboard.settings_validation import validate_dynamic_value

# エージェントランナーも起動時に読む設定。変えたら、ランナーの再起動も必要になる。
# environmentは、ランナーが起動するエージェントのコマンドへ引き継がれる。
RUNNER_SETTING_PREFIXES = ("agent.", "agents.", "runner.", "environment.")

# 保存のたびに作る設定の控えを、新しいものから何件残すか。
MAX_CONFIG_BACKUPS = 5


def load_settings_form(config_path: Path) -> SettingsTable:
    """設定画面用の項目定義と現在値を返す。"""
    data = _load_yaml_mapping(config_path)
    fields: list[SettingsTable] = []
    for key, value in flatten_config(data):
        field = make_field(key, value)
        fields.append(field)
    return {
        "fields": fields,
        "sections": SECTION_LABELS,
        "restart_required": True,
    }


def changed_setting_keys(config_path: Path, values: object) -> list[str]:
    """保存しようとしている値のうち、今の設定から変わる項目の名前を返す。"""
    if not isinstance(values, dict):
        return []
    current_values = dict(flatten_config(_load_yaml_mapping(config_path)))
    return sorted(
        key
        for key, value in values.items()
        if value != "__ARGOS_SECRET_UNCHANGED__" and key in current_values and current_values[key] != value
    )


def needs_runner_restart(keys: list[str]) -> bool:
    """エージェントランナーも読む設定が含まれるか判定する。"""
    return any(key.startswith(RUNNER_SETTING_PREFIXES) for key in keys)


def save_settings_form(config_path: Path, values: object) -> Path:
    """検証済みの設定値だけをYAMLへ保存し、退避ファイルのパスを返す。"""
    if not isinstance(values, dict) or not values:
        raise ValueError("保存する設定がありません")
    data = _load_yaml_mapping(config_path)
    current_values = dict(flatten_config(data))
    unknown = sorted(set(values) - set(current_values))
    if unknown:
        raise ValueError(f"未対応の設定項目です: {', '.join(unknown)}")

    normalized = {
        key: validate_dynamic_value(key, current_values[key], value)
        for key, value in values.items()
        if value != "__ARGOS_SECRET_UNCHANGED__"
    }
    for key, value in normalized.items():
        _nested_set(data, key, value)

    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = config_path.with_name(f"{config_path.name}.backup-{timestamp}")
    original = config_path.read_bytes()
    backup_path.write_bytes(original)
    os.chmod(backup_path, config_path.stat().st_mode & 0o777)
    _prune_backups(config_path, MAX_CONFIG_BACKUPS)

    rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=f".{config_path.name}.", dir=config_path.parent)
    try:
        with os.fdopen(fd, "wb") as temp_file:
            temp_file.write(rendered)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.chmod(temp_name, config_path.stat().st_mode & 0o777)
        os.replace(temp_name, config_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return backup_path


def _prune_backups(config_path: Path, keep: int) -> None:
    """設定の控えを、新しいものから keep 件だけ残して消す。

    控えの名前は日時順に並ぶ（`<設定ファイル名>.backup-<年月日-時分秒-マイクロ秒>`）ので、名前で並べる。
    消せなかった控えは、保存を失敗させずに残す。
    """
    backups = sorted(config_path.parent.glob(f"{config_path.name}.backup-*"), key=lambda path: path.name)
    for old in backups[: max(0, len(backups) - keep)]:
        try:
            old.unlink()
        except OSError:
            continue


def _load_yaml_mapping(config_path: Path) -> SettingsTable:
    """YAMLをルート辞書として読み込む。"""
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("config.yamlが見つかりません") from exc
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"config.yamlを読み込めません: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("config.yamlの形式が正しくありません")
    return data


def _nested_set(data: SettingsTable, dotted_key: str, value: object) -> None:
    """ドット区切りのキーへ値を設定する。"""
    parts = dotted_key.split(".")
    current = data
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value


