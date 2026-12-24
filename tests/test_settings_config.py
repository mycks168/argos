from pathlib import Path

import pytest
import yaml

from argos.services.dashboard import settings_config
from argos.services.dashboard.settings_config import (
    changed_setting_keys,
    load_settings_form,
    needs_runner_restart,
    save_settings_form,
)
from argos.services.dashboard.settings_form_fields import make_field


def test_input_devices_are_explained_and_validated(tmp_path):
    """機器設定を説明付きで表示し、不正な操作は保存前に拒否する。"""
    path = tmp_path / "config.yaml"
    path.write_text("ptt:\n  devices: []\n")
    field = next(field for field in load_settings_form(path)["fields"] if field["key"] == "ptt.devices")
    assert "製品ID" in field["description"]
    payload = [{"id": "1:2", "preset": "media_ptt"}]
    save_settings_form(path, {"ptt.devices": payload})
    assert yaml.safe_load(path.read_text())["ptt"]["devices"] == payload
    with pytest.raises(ValueError):
        save_settings_form(path, {"ptt.devices": [{"id": "1:2", "bindings": {"113": "shell"}}]})
    assert yaml.safe_load(path.read_text())["ptt"]["devices"] == payload


def _write_config(path: Path) -> None:
    """設定画面テスト用のYAMLを書く。"""
    path.write_text(
        """
audio:
  output_volume: 70
  listen_mode: wakeword
agents:
  antigravity:
    skip_permissions: false
location:
  provider: local
wakeword:
  enabled: false
remote_argos:
  timeout_seconds: 1800
custom:
  keep_me: value
""".lstrip(),
        encoding="utf-8",
    )


def test_load_settings_form_returns_descriptions_and_current_values(tmp_path):
    """現在値と初心者向け説明をまとめて取得できる。"""
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)

    result = load_settings_form(config_path)
    fields = {field["key"]: field for field in result["fields"]}

    assert fields["audio.output_volume"]["value"] == 70
    assert fields["audio.output_volume"]["description"]
    assert fields["location.provider"]["value"] == "local"
    assert fields["custom.keep_me"]["value"] == "value"
    assert fields["custom.keep_me"]["description"]
    assert fields["remote_argos.timeout_seconds"]["value"] == 1800
    assert fields["remote_argos.timeout_seconds"]["section_label"] == "リモートARGOS"
    assert "0なら" in fields["remote_argos.timeout_seconds"]["description"]
    assert result["restart_required"] is True


def test_save_settings_form_updates_only_allowed_values_and_creates_backup(tmp_path):
    """許可項目だけを更新し、元設定をバックアップする。"""
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)

    backup_path = save_settings_form(
        config_path,
        {
            "audio.output_volume": 55,
            "agents.antigravity.skip_permissions": True,
            "location.provider": "local",
        },
    )

    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    backup = yaml.safe_load(backup_path.read_text(encoding="utf-8"))
    assert saved["audio"]["output_volume"] == 55
    assert saved["agents"]["antigravity"]["skip_permissions"] is True
    assert saved["location"]["provider"] == "local"
    assert saved["custom"]["keep_me"] == "value"
    assert backup["audio"]["output_volume"] == 70


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"audio.output_volume": 101}, "0から100"),
        ({"location.provider": "unknown"}, "選択肢"),
        ({"unknown.value": True}, "未対応"),
        ({"wakeword.enabled": "true"}, "オンまたはオフ"),
    ],
)
def test_save_settings_form_rejects_invalid_values(tmp_path, values, message):
    """範囲外や未対応の入力を保存しない。"""
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)

    with pytest.raises(ValueError, match=message):
        save_settings_form(config_path, values)

    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["audio"]["output_volume"] == 70


def test_secret_values_are_masked_and_unchanged_marker_keeps_value(tmp_path):
    """トークンは画面へ返さず、変更なし指定では既存値を維持する。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("dashboard:\n  token: secret-value\n", encoding="utf-8")

    field = load_settings_form(config_path)["fields"][0]
    assert field["secret"] is True
    assert field["configured"] is True
    assert field["value"] == ""

    save_settings_form(config_path, {"dashboard.token": "__ARGOS_SECRET_UNCHANGED__"})
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["dashboard"]["token"] == "secret-value"


def test_changed_setting_keys_returns_only_changed_values(tmp_path):
    """今の設定から変わる項目だけを返す。未知の項目と、変えない秘密情報は含めない。"""
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    values = {
        "audio.output_volume": 70,
        "audio.listen_mode": "vad",
        "agents.antigravity.skip_permissions": True,
        "unknown.key": 1,
        "custom.keep_me": "__ARGOS_SECRET_UNCHANGED__",
    }
    assert changed_setting_keys(config_path, values) == ["agents.antigravity.skip_permissions", "audio.listen_mode"]
    assert changed_setting_keys(config_path, None) == []


def test_needs_runner_restart_for_agent_settings():
    """エージェント・ランナー・environmentの項目を変えたときだけ、ランナーの再起動が必要になる。"""
    assert needs_runner_restart(["audio.device", "agents.codex.model"])
    assert needs_runner_restart(["agent.slots"])
    assert needs_runner_restart(["runner.port"])
    assert needs_runner_restart(["environment.SLACK_WEBHOOK_URL"])
    assert not needs_runner_restart(["audio.device", "audio.output_device", "agent_extra"])
    assert not needs_runner_restart([])


def test_save_settings_form_keeps_only_latest_backups(tmp_path, monkeypatch):
    """設定の控えは、新しいものから5件だけ残す。ほかのファイルは消さない。"""
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    for index in range(6):
        (tmp_path / f"config.yaml.backup-20260101-00000{index}-000000").write_text("old", encoding="utf-8")
    (tmp_path / "other.yaml.backup-20250101-000000-000000").write_text("keep", encoding="utf-8")

    backup_path = save_settings_form(config_path, {"audio.output_volume": 50})

    backups = sorted(path.name for path in tmp_path.glob("config.yaml.backup-*"))
    assert len(backups) == 5
    assert backups[-1] == backup_path.name
    assert backups[0] == "config.yaml.backup-20260101-000002-000000"
    assert (tmp_path / "other.yaml.backup-20250101-000000-000000").exists()


def test_prune_backups_ignores_files_it_cannot_delete(tmp_path, monkeypatch):
    """消せない控えがあっても、保存を失敗させない。"""
    from argos.services.dashboard import settings_config

    config_path = tmp_path / "config.yaml"
    for index in range(3):
        (tmp_path / f"config.yaml.backup-2026010{index}").write_text("old", encoding="utf-8")

    def fail(self, missing_ok=False):
        raise OSError("busy")

    monkeypatch.setattr(Path, "unlink", fail)
    settings_config._prune_backups(config_path, 1)
    assert len(list(tmp_path.glob("config.yaml.backup-*"))) == 3


@pytest.mark.parametrize(
    ("current", "value", "expected"),
    [
        (True, False, False),
        (3, 4, 4),
        (1.5, 2, 2.0),
        ([1], [2], [2]),
        ({"a": 1}, {"b": 2}, {"b": 2}),
        ("text", "new", "new"),
    ],
)
def test_validate_dynamic_value_accepts_values_matching_current_type(current, value, expected):
    """既存値と同じ型の入力は、そのまま（小数は float にして）受け付ける。"""
    from argos.services.dashboard.settings_validation import validate_dynamic_value

    result = validate_dynamic_value("custom.value", current, value)

    assert result == expected
    assert type(result) is type(expected)


@pytest.mark.parametrize(
    ("current", "value", "message"),
    [
        (True, 1, "オンまたはオフ"),
        (3, True, "整数"),
        (3, 1.5, "整数"),
        (1.5, "x", "数値"),
        (1.5, False, "数値"),
        ([1], "x", "配列"),
        ({"a": 1}, [], "JSONオブジェクト"),
        ("text", 1, "10000文字以内"),
        ("text", "x" * 10001, "10000文字以内"),
    ],
)
def test_validate_dynamic_value_rejects_values_of_other_types(current, value, message):
    """既存値と違う型の入力を、型の名前を含む文言で拒否する。"""
    from argos.services.dashboard.settings_validation import validate_dynamic_value

    with pytest.raises(ValueError, match=message):
        validate_dynamic_value("custom.value", current, value)


def test_validate_dynamic_value_uses_field_definition_and_profile_parser():
    """定義のある項目は定義で、入力機器は起動時と同じ解析で確かめる。"""
    from argos.services.dashboard.settings_validation import validate_dynamic_value

    assert validate_dynamic_value("audio.output_volume", 70, 30) == 30
    with pytest.raises(ValueError, match="0から100"):
        validate_dynamic_value("audio.output_volume", 70, 101)
    assert validate_dynamic_value("ptt.devices", [], []) == []
    with pytest.raises(ValueError):
        validate_dynamic_value("ptt.devices", [], [{"name": "x"}])


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ({"type": "boolean", "label": "L"}, True, True),
        ({"type": "text", "label": "L"}, "  abc  ", "abc"),
        ({"type": "select", "label": "L", "options": [{"value": "a"}, "bad"]}, "a", "a"),
        ({"type": "integer", "label": "L", "min": 0, "max": 10}, 5, 5),
        ({"type": "number", "label": "L"}, 1.5, 1.5),
    ],
)
def test_validate_value_accepts_each_field_type(field, value, expected):
    """項目の型ごとに、正しい入力を保存用の値にする。"""
    from argos.services.dashboard.settings_validation import _validate_value

    assert _validate_value(field, value) == expected


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ({"type": "text", "label": "L"}, "x" * 501, "500文字以内"),
        ({"type": "text", "label": "L"}, 1, "500文字以内"),
        ({"type": "select", "label": "L", "options": "bad"}, "a", "選択肢"),
        ({"type": "integer", "label": "L"}, 1.5, "整数"),
        ({"type": "number", "label": "L"}, True, "数値"),
        ({"type": "number", "label": "L", "min": 0, "max": 1}, 2, "0から1"),
        ({"type": "color", "label": "L"}, 1, "未対応"),
    ],
)
def test_validate_value_rejects_invalid_input_for_each_field_type(field, value, message):
    """項目の型ごとに、正しくない入力を拒否する。"""
    from argos.services.dashboard.settings_validation import _validate_value

    with pytest.raises(ValueError, match=message):
        _validate_value(field, value)


@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "見つかりません"), (b"\xff\xfe", "読み込めません"), (b"- a\n- b\n", "形式が正しくありません")],
)
def test_load_settings_form_reports_unreadable_config(tmp_path, content, message):
    """config.yaml がない・読めない・表でないときは、理由を添えて例外にする。"""
    config_path = tmp_path / "config.yaml"
    if content is not None:
        config_path.write_bytes(content)
    with pytest.raises(ValueError, match=message):
        settings_config.load_settings_form(config_path)


def test_changed_setting_keys_ignores_non_table_values(tmp_path):
    """表でない値が届いたら、変わる項目はないものとして扱う。"""
    assert settings_config.changed_setting_keys(tmp_path / "config.yaml", ["a"]) == []


def test_save_settings_form_rejects_empty_values(tmp_path):
    """空の保存は受け付けない。"""
    with pytest.raises(ValueError, match="保存する設定がありません"):
        settings_config.save_settings_form(tmp_path / "config.yaml", {})


def test_nested_set_creates_missing_parent_table():
    """途中の段が表でなくなっていても、表を作って値を入れる。"""
    data = {"audio": "broken"}
    settings_config._nested_set(data, "audio.device", "hw:1")
    assert data == {"audio": {"device": "hw:1"}}


def test_save_settings_form_removes_temp_file_when_replace_fails(tmp_path, monkeypatch):
    """書き換えに失敗したら、一時ファイルを残さない。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("ptt:\n  enabled: true\n", encoding="utf-8")

    def _fail_replace(_source, _target):
        """書き換えを失敗させる。"""
        raise OSError("disk full")

    monkeypatch.setattr(settings_config.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="disk full"):
        settings_config.save_settings_form(config_path, {"ptt.enabled": False})
    assert not list(tmp_path.glob(".config.yaml.*"))


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("audio.input_devices", ["hw:0"], "audio-input-list"),
        ("audio.device", "hw:0", "audio-input"),
        ("audio.output_device", "hw:0", "audio-output"),
        ("extra.ratio", 0.5, "number"),
        ("extra.items", ["a"], "json"),
    ],
)
def test_make_field_picks_input_type(key, value, expected):
    """入力機器・小数・一覧の項目は、それぞれの入力の形式で出す。"""
    assert make_field(key, value)["type"] == expected
