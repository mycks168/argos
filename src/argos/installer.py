"""ARGOS一式インストーラの計画生成CLI。"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from argos.install.agent_limit_cron import try_ensure_agent_limit_cron
from argos.install.config_files import (
    ensure_config_file,
    ensure_core_config_defaults,
    ensure_reminder_dashboard_token,
    ensure_tts_filter_shared_token,
    migrate_config,
)
from argos.install.configure import configure_config
from argos.install.desktop import (
    apply_knob_key_choice,
    apply_window_layout_choice,
    install_chromium_policy,
)
from argos.install.host_setup import (
    bootstrap_host,
    ensure_project_owner,
    ensure_service_home_dirs,
    remove_inaccessible_venv,
    uv_sync,
)
from argos.install.plan import (
    DEFAULT_MANIFEST,
    InstallLocations,
    InstallPlan,
    build_install_plan,
    format_plan,
    load_manifest,
    plan_to_dict,
    refresh_plan_uid,
    service_account,
)
from argos.install.prompts import CONSOLE_PROMPT, Prompt
from argos.install.system_commands import CommandRunner, user_session_env
from argos.install.systemd_units import (
    apply_service,
    enable_service,
    reload_systemd,
    restart_service,
)

DEFAULT_PROJECT_EXTRAS = ("face",)


KIOSK_SERVICE = "argos-dashboard-kiosk"


AGENT_LIMIT_SERVICE = "agent-limit"


@dataclass(frozen=True)
class ApplyOptions:
    """計画の実行のしかた。enable=サービスを有効にする、configure=対話で設定する、restart_services=最後に再起動する。"""

    enable: bool = True
    configure: bool = False
    restart_services: bool = False


DEFAULT_APPLY_OPTIONS = ApplyOptions()


def apply_plan(
    plan: InstallPlan,
    options: ApplyOptions = DEFAULT_APPLY_OPTIONS,
    *,
    runner: CommandRunner = subprocess.run,
    prompt: Prompt = CONSOLE_PROMPT,
) -> None:
    """インストール計画を実行する。"""
    plan = _prepare_project(plan, options, runner=runner, prompt=prompt)
    _install_project(plan, runner=runner)
    if options.enable:
        _enable_services(plan, options, runner=runner, prompt=prompt)


def _has_service(plan: InstallPlan, name: str) -> bool:
    """計画に、その名前の同梱サービスがあるか。"""
    return any(service.name == name for service in plan.services)


def _prepare_project(plan: InstallPlan, options: ApplyOptions, *, runner: CommandRunner, prompt: Prompt) -> InstallPlan:
    """専用機の準備と、設定ファイルの用意・対話での設定をする。専用ユーザーを作ったときは uid を入れ直した計画を返す。"""
    project_dir = Path(plan.project_dir)
    if plan.bootstrap:
        bootstrap_host(plan, runner=runner)
        plan = refresh_plan_uid(plan)
    ensure_project(project_dir)
    ensure_config_file(project_dir)
    ensure_core_config_defaults(project_dir / "config.yaml")
    if options.configure:
        configure_config(project_dir / "config.yaml", runner=runner, input_func=prompt.ask, output_func=prompt.tell)
    return plan


def _install_project(plan: InstallPlan, *, runner: CommandRunner) -> None:
    """仮想環境を作り、同梱サービスのユニットと設定を置いて、トークンをそろえる。"""
    project_dir = Path(plan.project_dir)
    if plan.bootstrap:
        # インストーラより前の sudo uv run が、root 所有の .venv を作っていることがある。
        # 仮想環境を作る前に、プロジェクトをサービス用のユーザーへ渡す。
        ensure_project_owner(project_dir, plan.service_user, plan.service_group, runner=runner)
        remove_inaccessible_venv(project_dir, plan.service_user, runner=runner)
    uv_sync(project_dir, runner=runner, user=plan.service_user, home=plan.service_home, extras=DEFAULT_PROJECT_EXTRAS)
    if _has_service(plan, KIOSK_SERVICE):
        install_chromium_policy(project_dir, runner=runner)
    if any(service.kind == "user" for service in plan.services):
        ensure_service_home_dirs(plan, runner=runner)
    for service in plan.services:
        apply_service(service, plan, runner=runner)
    ensure_tts_filter_shared_token(project_dir)
    ensure_reminder_dashboard_token(project_dir)
    if plan.bootstrap:
        ensure_project_owner(project_dir, plan.service_user, plan.service_group, runner=runner)


def _enable_services(plan: InstallPlan, options: ApplyOptions, *, runner: CommandRunner, prompt: Prompt) -> None:
    """サービスを有効にし、対話で答えたデスクトップとの連携を反映する。--update では最後に再起動する。"""
    config_path = Path(plan.project_dir) / "config.yaml"
    if plan.bootstrap and _has_service(plan, KIOSK_SERVICE):
        runner(["systemctl", "enable", "--now", "lightdm.service"], check=True)
    if _has_service(plan, AGENT_LIMIT_SERVICE):
        try_ensure_agent_limit_cron(plan, runner=runner, output_func=prompt.tell)
    reload_systemd(plan, runner=runner)
    for service in plan.services:
        enable_service(service, plan, runner=runner)
    if options.configure:
        apply_window_layout_choice(plan, config_path, runner=runner, output_func=prompt.tell)
        apply_knob_key_choice(plan, config_path, runner=runner, output_func=prompt.tell)
    if options.restart_services:
        for service in plan.services:
            restart_service(service, plan, runner=runner)


def update_project(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """ARGOSプロジェクトをGitで更新する。"""
    project_dir = Path(plan.project_dir)
    if not (project_dir / ".git").exists():
        raise FileNotFoundError(f"Gitリポジトリではありません: {project_dir}")
    env_args = [f"HOME={plan.service_home}", *user_session_env(plan.account.resolved_uid())]
    runner(["sudo", "-u", plan.service_user, "env", *env_args, "git", "-C", str(project_dir), "pull", "--ff-only"], check=True)


def ensure_project(project_dir: Path) -> None:
    """ARGOSプロジェクトらしいディレクトリか確認する。"""
    if not (project_dir / "pyproject.toml").exists():
        raise FileNotFoundError(f"pyproject.toml が見つかりません: {project_dir}")


def main(argv: list[str] | None = None) -> int:
    """ARGOSインストール計画CLIを実行する。"""
    parser = argparse.ArgumentParser(description="ARGOS一式のインストール計画を表示する")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="サービスマニフェストのパス")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd(), help="ARGOSプロジェクトディレクトリ")
    parser.add_argument("--system-unit-dir", type=Path, default=Path("/etc/systemd/system"), help="system unit出力先")
    parser.add_argument(
        "--user-unit-dir",
        type=Path,
        default=None,
        help="user unit出力先。未指定ならARGOS専用ユーザーの ~/.config/systemd/user",
    )
    parser.add_argument("--user", default="argos", help="systemdサービス実行ユーザー")
    parser.add_argument("--group", default="", help="systemdサービス実行グループ。未指定なら--userと同じ")
    parser.add_argument("--home", type=Path, default=None, help="ARGOS専用ユーザーのホームディレクトリ")
    parser.add_argument("--bootstrap", action="store_true", help="ARGOS専用ユーザー作成、OSパッケージ導入、linger設定も行う")
    parser.add_argument(
        "--os-package",
        action="append",
        default=None,
        help="bootstrap時にaptで入れるOSパッケージ。複数指定可。未指定なら標準セットを使う",
    )
    parser.add_argument("--json", action="store_true", help="計画をJSONで出力する")
    parser.add_argument("--apply", action="store_true", help="計画を実行する")
    parser.add_argument("--update", action="store_true", help="Git pull後に再インストールし、既定サービスを再起動する")
    parser.add_argument("--configure", action="store_true", help="config.yamlを対話式に設定する")
    parser.add_argument(
        "--migrate-config",
        action="store_true",
        help=".envをconfig.yamlへ変換する。インストールやサービス再起動は行わない",
    )
    parser.add_argument("--no-enable", action="store_true", help="unit生成だけ行い、enable/startは行わない")
    args = parser.parse_args(argv)

    if args.migrate_config:
        try:
            config_path = migrate_config(args.project_dir.resolve())
        except (FileNotFoundError, FileExistsError, ValueError) as exc:
            parser.error(str(exc))
        print(f"設定を移行しました: {config_path}")
        return 0

    services = load_manifest(args.manifest)
    service_home = args.home or Path("/home") / args.user
    user_unit_dir = args.user_unit_dir or service_home / ".config/systemd/user"
    plan = build_install_plan(
        services,
        InstallLocations(args.project_dir.resolve(), args.system_unit_dir, user_unit_dir.expanduser()),
        service_account(args.user, args.group, service_home),
        bootstrap=args.bootstrap,
        os_packages=args.os_package,
    )
    if args.json:
        print(json.dumps(plan_to_dict(plan), ensure_ascii=False, indent=2))
    else:
        print(format_plan(plan))
    if args.update:
        update_project(plan)
    if args.apply or args.update:
        apply_plan(plan, ApplyOptions(enable=not args.no_enable, configure=args.configure, restart_services=args.update and not args.no_enable))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
