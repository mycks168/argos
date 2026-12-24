"""config.yaml の値を、設定画面の項目（表示名・説明・入力の形式・秘密の扱い）に組み立てる。"""

from __future__ import annotations

from argos.services.dashboard.settings_catalog import (
    DESCRIPTION_BY_KEY,
    FIELD_BY_KEY,
    SECTION_LABELS,
    SettingsTable,
)

SECRET_SUFFIXES = ("token", "bearer_token", "view_key", "keyword_hash")


def flatten_config(data: SettingsTable, prefix: str = "") -> list[tuple[str, object]]:
    """設定辞書を画面編集可能なドット区切り項目へ展開する。"""
    result: list[tuple[str, object]] = []
    for name, value in data.items():
        key = f"{prefix}.{name}" if prefix else str(name)
        if isinstance(value, dict):
            result.extend(flatten_config(value, key))
        else:
            result.append((key, value))
    return result


def make_field(key: str, value: object) -> SettingsTable:
    """現在値から画面項目の表示情報と入力形式を組み立てる。"""
    override = FIELD_BY_KEY.get(key, {})
    section = key.split(".", 1)[0]
    leaf = key.rsplit(".", 1)[-1]
    field: SettingsTable = {
        "key": key,
        "section": section,
        "section_label": SECTION_LABELS.get(section, section),
        "label": override.get("label", _humanize_key(leaf)),
        "description": DESCRIPTION_BY_KEY.get(key, override.get("description", _fallback_description(key))),
        "advanced": True,
    }
    field.update({name: value for name, value in override.items() if name not in {"key", "section", "value"}})

    if key == "audio.input_devices":
        field["type"] = "audio-input-list"
    elif key == "audio.device":
        field["type"] = "audio-input"
    elif key == "audio.output_device":
        field["type"] = "audio-output"
    elif isinstance(value, bool):
        field["type"] = "boolean"
    elif isinstance(value, int):
        field["type"] = "integer"
    elif isinstance(value, float):
        field["type"] = "number"
        field.setdefault("step", "any")
    elif isinstance(value, (list, dict)):
        field["type"] = "json"
    else:
        field["type"] = "text"

    secret = leaf.endswith(SECRET_SUFFIXES)
    field["secret"] = secret
    field["configured"] = bool(value) if secret else False
    field["value"] = "" if secret else value
    return field


def _humanize_key(key: str) -> str:
    """英語キーを最低限読みやすい表示名へ変換する。"""
    words = {
        "enabled": "有効",
        "url": "接続URL",
        "path": "保存先",
        "model": "モデル",
        "command": "実行コマンド",
        "home": "ホームディレクトリ",
        "token": "認証トークン",
        "port": "ポート番号",
        "host": "待受アドレス",
        "speaker": "話者ID",
        "provider": "取得元・プロバイダー",
    }
    return words.get(key, key.replace("_", " "))


def _fallback_description(key: str) -> str:
    """個別説明がない拡張項目にも用途の手掛かりを表示する。"""
    parent, _, leaf = key.rpartition(".")
    suffixes = {
        "enabled": "この機能を使用するかどうかを切り替えます。",
        "timeout_seconds": "応答や処理を待つ最大秒数です。",
        "interval_seconds": "処理を繰り返す間隔です。",
        "model": "この機能で使用するモデル名です。空なら標準値を使います。",
        "command": "この機能を起動するコマンドです。",
        "home": "この機能が設定や履歴を保存するホームディレクトリです。",
        "extra_args": "コマンド起動時に追加で渡す引数です。",
        "sandbox": "外部操作を隔離するサンドボックスを使用します。",
    }
    return suffixes.get(leaf, f"{parent or 'ARGOS'}機能の「{leaf}」を調整する詳細設定です。")
