"""インストーラの部品（argos.install）の、分岐ごとの細かい動きのテスト。"""

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from argos import installer as installer_entry
from argos.install import (
    agent_limit_cron,
    agent_slots,
    config_files,
    configure,
    desktop,
    host_setup,
    plan,
    system_commands,
    systemd_units,
)
from argos.install.plan import (
    BundledService,
    InstallLocations,
    build_install_plan,
    service_account,
)
from argos.installer import (
    ApplyOptions,
    apply_plan,
    ensure_project,
    main,
    update_project,
)
from argos.yaml_config import load_yaml_environment


def _plan(tmp_path, services=(), *, bootstrap=False):
    """一時フォルダの中だけを使うインストール計画を作る。"""
    locations = InstallLocations(tmp_path / "argos", tmp_path / "system", tmp_path / "user")
    return build_install_plan(list(services), locations, service_account("argos", "argos", tmp_path / "home"), bootstrap=bootstrap)


class Recorder:
    """外部コマンドを記録し、決めておいた結果を返す偽の runner。"""

    def __init__(self, returncode=0, stdout=""):
        """返す終了コードと標準出力を決める。"""
        self.commands = []
        self.result = SimpleNamespace(returncode=returncode, stdout=stdout)

    def __call__(self, command, **kwargs):
        """コマンドを記録して結果を返す。"""
        self.commands.append(list(command))
        return self.result


def _project(tmp_path):
    """pyproject.toml と設定サンプルだけを持つプロジェクトを作る。"""
    project = tmp_path / "argos"
    project.mkdir(parents=True, exist_ok=True)
    (project / "pyproject.toml").write_text("[project]\nname='argos'\n", encoding="utf-8")
    (project / "config.yaml.example").write_text("runtime:\n  dry_run: true\n", encoding="utf-8")
    return project


# --- agent_limit_cron ---


def test_agent_limit_cron_skips_without_updater(tmp_path):
    """更新スクリプトがなければ crontab に触れない。"""
    runner = Recorder()
    agent_limit_cron.ensure_agent_limit_cron(_plan(tmp_path), runner=runner)
    assert runner.commands == []


def test_try_agent_limit_cron_warns_and_continues(tmp_path, monkeypatch):
    """cron の登録に失敗しても警告だけ出して続ける。"""

    def failing(plan, *, runner):
        """登録の失敗を起こす。"""
        raise subprocess.CalledProcessError(1, ["crontab"])

    monkeypatch.setattr(agent_limit_cron, "ensure_agent_limit_cron", failing)
    messages = []
    agent_limit_cron.try_ensure_agent_limit_cron(_plan(tmp_path), runner=Recorder(), output_func=messages.append)
    assert messages and messages[0].startswith("警告: agent-limitのcron登録に失敗しました")


# --- agent_slots ---


def test_prepare_unified_slots_rejects_non_list():
    """agent.slots が配列でなければ設定の誤りとして止める。"""
    with pytest.raises(ValueError, match="配列"):
        agent_slots.prepare_unified_slots_for_configure({"ARGOS_AGENT_SLOTS_JSON": '{"name": "x"}'})


def _answers(*replies):
    """順に答える input_func を作る。"""
    queue = list(replies)
    return lambda prompt: queue.pop(0)


def test_ask_agent_slots_keeps_slots_for_unknown_provider():
    """知らない provider が入っていたら、スロットを変えずに知らせる。"""
    values = {"ARGOS_AGENT_SLOT_1": "作業,codex,/opt/argos"}
    messages = []
    agent_slots.ask_agent_slots(values, input_func=_answers("codex,unknown"), output_func=messages.append)
    assert values == {"ARGOS_AGENT_SLOT_1": "作業,codex,/opt/argos"}
    assert any("未対応のproviderです: unknown" in message for message in messages)


def test_ask_agent_slots_keeps_slots_when_only_separators():
    """区切りだけが入力されたら、スロットを変えずに知らせる。"""
    values = {"ARGOS_AGENT_SLOT_1": "作業,codex,/opt/argos"}
    messages = []
    agent_slots.ask_agent_slots(values, input_func=_answers(" , "), output_func=messages.append)
    assert values == {"ARGOS_AGENT_SLOT_1": "作業,codex,/opt/argos"}
    assert any("providerが指定されなかった" in message for message in messages)


def test_ask_agent_slots_drops_voice_and_model_when_none_words():
    """話者もモデルも「なし」なら、名前・provider・作業フォルダの3つだけを書く。"""
    values = {}
    agent_slots.ask_agent_slots(values, input_func=_answers("claude", "", "", "なし", "既定"), output_func=lambda message: None)
    assert values["ARGOS_AGENT_SLOT_1"] == "Claude,claude,/home/argos"


@pytest.mark.parametrize(
    ("voice", "model", "expected"),
    [
        ("", "", "名前,codex,/w"),
        ("2", "", "名前,codex,/w,2"),
        ("", "gpt", "名前,codex,/w,,gpt"),
        ("2", "gpt", "名前,codex,/w,2,gpt"),
    ],
)
def test_format_slot_value(voice, model, expected):
    """話者とモデルの有無に応じて、後ろの欄を省く。"""
    assert agent_slots.format_slot_value("名前", "codex", "/w", voice=voice, model=model) == expected


def test_read_agent_slot_values_skips_slot_without_name():
    """名前が空のスロットは読み飛ばす。"""
    values = {"ARGOS_AGENT_SLOT_1": ",codex,/w", "ARGOS_AGENT_SLOT_2": "作業,codex,/w"}
    assert [slot["name"] for slot in agent_slots.read_agent_slot_values(values)] == ["作業"]


def test_first_slot_for_provider_returns_empty_when_missing():
    """同じ provider のスロットがなければ空を返す。"""
    assert agent_slots.first_slot_for_provider([{"provider": "codex"}], "claude") == {}


# --- config_files ---


def test_copy_env_example_as_service_user(tmp_path):
    """ユーザー指定があれば、そのユーザーとして .env を作り権限を絞る。"""
    (tmp_path / ".env.example").write_text("A=1\n", encoding="utf-8")
    runner = Recorder()
    config_files.copy_env_example(tmp_path, runner=runner, user="argos", home="/home/argos")
    assert runner.commands == [
        ["sudo", "-u", "argos", "cp", str(tmp_path / ".env.example"), str(tmp_path / ".env")],
        ["sudo", "-u", "argos", "chmod", "600", str(tmp_path / ".env")],
    ]


def test_copy_env_example_locally_restricts_permissions(tmp_path):
    """ユーザー指定がなければ自分でコピーし、所有者だけが読めるようにする。"""
    (tmp_path / ".env.example").write_text("A=1\n", encoding="utf-8")
    config_files.copy_env_example(tmp_path)
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\n"
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600


def test_ensure_config_file_without_any_source(tmp_path):
    """設定のもとが何もなければ、サンプルのパスを添えて止める。"""
    with pytest.raises(FileNotFoundError, match="config.yaml.example"):
        config_files.ensure_config_file(tmp_path)


def test_ensure_agent_runner_token_keeps_existing():
    """Runner のトークンがすでにあれば作り直さない。"""
    values = {"ARGOS_AGENT_RUNNER_TOKEN": "keep"}
    assert config_files.ensure_agent_runner_token(values) is False
    assert values["ARGOS_AGENT_RUNNER_TOKEN"] == "keep"


def test_select_shared_token_prefers_service_then_generates():
    """本体側が仮の値ならサービス側を使い、どちらも仮なら新しく作る。"""
    assert config_files.select_shared_token("change-me", "service") == "service"
    generated = config_files.select_shared_token("", "changeme")
    assert generated and config_files.is_real_token(generated)


def test_read_env_values_skips_comments_and_missing(tmp_path):
    """ない .env は空、コメントや形の違う行は読み飛ばす。"""
    assert config_files.read_env_values(tmp_path / "none.env") == {}
    env = tmp_path / ".env"
    env.write_text("# c\n\nnoequal\n1BAD=x\nGOOD=1\n", encoding="utf-8")
    assert config_files.read_env_values(env) == {"GOOD": "1"}


def test_write_env_values_keeps_comments_and_appends_new(tmp_path):
    """コメントと知らない行は残し、ない値は末尾に足す。"""
    env = tmp_path / ".env"
    env.write_text("# c\n\nnoequal\nKEEP=1\nSET=old\n", encoding="utf-8")
    config_files.write_env_values(env, {"SET": "new", "ADD": "2"})
    assert env.read_text(encoding="utf-8") == "# c\n\nnoequal\nKEEP=1\nSET=new\nADD=2\n"


def test_migrate_config_without_env(tmp_path):
    """移行元の .env がなければ、そのパスを添えて止める。"""
    with pytest.raises(FileNotFoundError, match=".env"):
        config_files.migrate_config(tmp_path)


# --- configure ---


def test_list_alsa_devices_handles_missing_command():
    """コマンドが見つからなければ候補なしにする。"""

    def missing(command, **kwargs):
        """コマンドがないときの失敗を起こす。"""
        raise FileNotFoundError(command[0])

    assert configure.list_alsa_devices(["arecord", "-L"], runner=missing) == []


def test_list_alsa_devices_skips_virtual_devices():
    """null などの仮想デバイスは候補から外す。"""
    virtual = sorted(configure.ALSA_VIRTUAL_DEVICES)[0]
    runner = Recorder(stdout=f"{virtual}\n    説明\nhw:CARD=USB\n")
    assert configure.list_alsa_devices(["arecord", "-L"], runner=runner) == ["hw:CARD=USB"]


# --- desktop ---


def _chown_as_root(monkeypatch):
    """root として動いていることにして、chown の呼び出しを記録する。"""
    calls = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(shutil, "chown", lambda path, user, group: calls.append((Path(path).name, user, group)))
    return calls


def _labwc_rc(plan_value, text):
    """サービスユーザーの rc.xml を書く。"""
    config = Path(plan_value.service_home) / ".config/labwc/rc.xml"
    config.parent.mkdir(parents=True)
    config.write_text(text, encoding="utf-8")
    return config


def test_enable_multitouch_as_root_gives_backup_to_service_user(tmp_path, monkeypatch):
    """root で動くときは、作ったバックアップをサービスユーザーの持ち物にする。"""
    calls = _chown_as_root(monkeypatch)
    plan_value = _plan(tmp_path)
    _labwc_rc(plan_value, '<openbox_config><touch mouseEmulation="yes" /></openbox_config>')
    desktop.enable_multitouch(plan_value, runner=Recorder(), output_func=lambda message: None)
    assert calls == [("rc.xml.before-argos-touch", "argos", "argos")]


def test_block_media_keys_inline_keyboard_as_root(tmp_path, monkeypatch):
    """同じ行に続く </keyboard> の前へ足し、root ならバックアップの持ち主を直す。"""
    calls = _chown_as_root(monkeypatch)
    plan_value = _plan(tmp_path)
    config = _labwc_rc(plan_value, "<openbox_config><keyboard><default /></keyboard></openbox_config>\n")
    desktop.block_media_keys_for_apps(plan_value, runner=Recorder(), output_func=lambda message: None)
    text = config.read_text(encoding="utf-8")
    assert "XF86AudioPlay" in text
    assert "\t</keyboard></openbox_config>" in text
    assert len(calls) == 1 and calls[0][1:] == ("argos", "argos")


# --- host_setup ---


def test_bootstrap_host_configures_kiosk_when_planned(tmp_path, monkeypatch):
    """キオスクを入れる計画なら、自動ログインも設定する。"""
    done = []
    for name in ("ensure_service_user", "install_os_packages", "ensure_uv_for_user", "add_service_groups", "enable_linger"):
        monkeypatch.setattr(host_setup, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(host_setup, "configure_kiosk_display", lambda plan, *, runner: done.append(plan.service_user))
    kiosk = BundledService("argos-dashboard-kiosk", "kiosk", "user", "core")
    host_setup.bootstrap_host(_plan(tmp_path, [kiosk]), runner=Recorder())
    assert done == ["argos"]


def test_ensure_service_user_skips_existing_user(tmp_path, monkeypatch):
    """ユーザーがすでにいれば作らない。"""
    monkeypatch.setattr(host_setup, "user_exists", lambda user: True)
    runner = Recorder()
    host_setup.ensure_service_user(_plan(tmp_path), runner=runner)
    assert runner.commands == []


def test_user_exists(monkeypatch):
    """ユーザーがいるかを pwd で確かめる。"""
    monkeypatch.setattr(host_setup.pwd, "getpwnam", lambda name: object() if name == "argos" else (_ for _ in ()).throw(KeyError(name)))
    assert host_setup.user_exists("argos") is True
    assert host_setup.user_exists("nobody-here") is False


def test_install_os_packages_without_packages():
    """入れるパッケージがなければ apt を呼ばない。"""
    runner = Recorder()
    host_setup.install_os_packages([], runner=runner)
    assert runner.commands == []


def test_select_available_package_falls_back_to_first():
    """どれも見つからなければ最初の候補を使う。"""
    assert host_setup.select_available_package(["a", "b"], runner=Recorder(returncode=1)) == "a"


def test_group_exists(monkeypatch):
    """グループがあるかを grp で確かめる。"""
    monkeypatch.setattr(host_setup.grp, "getgrnam", lambda name: object() if name == "audio" else (_ for _ in ()).throw(KeyError(name)))
    assert host_setup.group_exists("audio") is True
    assert host_setup.group_exists("nothing") is False


def test_enable_linger_starts_user_manager_when_uid_known(monkeypatch):
    """uid が分かれば、そのユーザーの systemd も起動する。"""
    monkeypatch.setattr(host_setup, "lookup_uid", lambda user: "1234")
    runner = Recorder()
    host_setup.enable_linger("argos", runner=runner)
    assert runner.commands[-1] == ["sudo", "systemctl", "start", "user@1234.service"]


def test_remove_inaccessible_venv_keeps_usable_venv(tmp_path):
    """サービスユーザーが使える仮想環境は消さない。"""
    (tmp_path / ".venv").mkdir()
    runner = Recorder(returncode=0)
    host_setup.remove_inaccessible_venv(tmp_path, "argos", runner=runner)
    assert len(runner.commands) == 1


def test_uv_sync_skips_without_pyproject(tmp_path):
    """pyproject.toml がないフォルダでは uv sync しない。"""
    runner = Recorder()
    host_setup.uv_sync(tmp_path, runner=runner)
    assert runner.commands == []


# --- plan ---


@pytest.mark.parametrize(
    ("payload", "message"),
    [({"services": {}}, "配列"), ({"services": [1]}, "オブジェクト"), ({"services": [{"name": "x"}]}, "必須項目")],
)
def test_load_manifest_rejects_broken_definitions(tmp_path, payload, message):
    """サービス一覧の形が違えば、何が違うかを添えて止める。"""
    manifest = tmp_path / "services.json"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        plan.load_manifest(manifest)


# --- system_commands ---


def test_user_session_env_without_uid():
    """uid が分からなければ環境変数を足さない。"""
    assert system_commands.user_session_env("") == []


def test_write_root_file_falls_back_to_sudo(tmp_path, monkeypatch):
    """書けない場所には一時ファイルを作って sudo install で置き、一時ファイルは消す。"""

    def deny(self, *args, **kwargs):
        """書き込みの権限がないことにする。"""
        raise PermissionError(str(self))

    target = tmp_path / "etc" / "argos.conf"
    monkeypatch.setattr(Path, "write_text", deny)
    runner = Recorder()
    system_commands.write_root_file(target, "x", runner=runner)
    command = runner.commands[0]
    assert command[:5] == ["sudo", "install", "-D", "-m", "644"]
    assert command[-1] == str(target)
    assert not Path(command[-2]).exists()


# --- systemd_units ---


def test_apply_service_skips_missing_optional_source(tmp_path):
    """任意のサービスはソースがなくても飛ばすだけにする。"""
    service = BundledService("extra", "extra", "system", "optional", source="services/extra")
    runner = Recorder()
    systemd_units.apply_service(service, _plan(tmp_path), runner=runner)
    assert runner.commands == []


def test_apply_service_requires_core_source(tmp_path):
    """必須のサービスのソースがなければ、パスを添えて止める。"""
    service = BundledService("core", "core", "system", "core", source="services/core")
    with pytest.raises(FileNotFoundError, match="services/core"):
        systemd_units.apply_service(service, _plan(tmp_path), runner=Recorder())


def test_restart_service_skips_disabled_service(tmp_path):
    """既定で有効にしないサービスは再起動しない。"""
    service = BundledService("x", "x", "system", "core", unit="systemd/x.service")
    runner = Recorder()
    systemd_units.restart_service(service, _plan(tmp_path), runner=runner)
    assert runner.commands == []


# --- installer（入口と適用の流れ） ---


def test_apply_plan_configure_and_bootstrap_kiosk_flow(tmp_path, monkeypatch):
    """対話の設定・キオスクの lightdm・利用枠の cron・デスクトップ連携を、順に呼ぶ。"""
    _project(tmp_path)
    calls = []
    names = (
        "bootstrap_host",
        "ensure_project_owner",
        "remove_inaccessible_venv",
        "uv_sync",
        "install_chromium_policy",
        "ensure_service_home_dirs",
        "apply_service",
        "enable_service",
        "reload_systemd",
    )
    for name in names:
        monkeypatch.setattr(installer_entry, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(installer_entry, "refresh_plan_uid", lambda plan_value: plan_value)
    for name in ("configure_config", "try_ensure_agent_limit_cron", "apply_window_layout_choice", "apply_knob_key_choice"):
        monkeypatch.setattr(installer_entry, name, lambda *args, _name=name, **kwargs: calls.append(_name))
    services = [
        BundledService("argos-dashboard-kiosk", "kiosk", "user", "core"),
        BundledService("agent-limit", "limit", "cron", "core"),
    ]
    runner = Recorder()
    apply_plan(_plan(tmp_path, services, bootstrap=True), ApplyOptions(configure=True), runner=runner)
    assert calls == ["configure_config", "try_ensure_agent_limit_cron", "apply_window_layout_choice", "apply_knob_key_choice"]
    assert ["systemctl", "enable", "--now", "lightdm.service"] in runner.commands
    assert load_yaml_environment(tmp_path / "argos" / "config.yaml")["DRY_RUN"] == "true"


def test_update_project_requires_git(tmp_path):
    """Git の作業フォルダでなければ、パスを添えて止める。"""
    with pytest.raises(FileNotFoundError, match="Gitリポジトリではありません"):
        update_project(_plan(tmp_path), runner=Recorder())


def test_ensure_project_requires_pyproject(tmp_path):
    """pyproject.toml がなければ ARGOS のフォルダではないとして止める。"""
    with pytest.raises(FileNotFoundError, match="pyproject.toml"):
        ensure_project(tmp_path)


def test_main_migrate_config_reports_error(tmp_path):
    """移行できなければ、引数の誤りとして理由を出して終わる。"""
    with pytest.raises(SystemExit):
        main(["--migrate-config", "--project-dir", str(tmp_path)])


def _empty_manifest(tmp_path):
    """サービスが1つもないマニフェストを作る。"""
    manifest = tmp_path / "services.json"
    manifest.write_text('{"services": []}', encoding="utf-8")
    return manifest


def test_main_update_pulls_then_applies_with_restart(tmp_path, monkeypatch, capsys):
    """--update は git pull のあとに適用し、最後に再起動する。"""
    calls = []
    monkeypatch.setattr(installer_entry, "update_project", lambda plan_value: calls.append("update"))
    monkeypatch.setattr(installer_entry, "apply_plan", lambda plan_value, options: calls.append(options))
    main(["--manifest", str(_empty_manifest(tmp_path)), "--project-dir", str(tmp_path), "--update"])
    assert calls == ["update", ApplyOptions(enable=True, configure=False, restart_services=True)]


def test_module_entry_prints_plan(tmp_path, monkeypatch, capsys):
    """python -m argos.installer で計画を表示できる。"""
    monkeypatch.setattr(sys, "argv", ["argos-install", "--manifest", str(_empty_manifest(tmp_path)), "--project-dir", str(tmp_path), "--json"])
    monkeypatch.delitem(sys.modules, "argos.installer", raising=False)
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("argos.installer", run_name="__main__")
    assert exit_info.value.code == 0
    assert json.loads(capsys.readouterr().out)["service_user"] == "argos"
