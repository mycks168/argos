"""同梱サービスの systemd のユニットの生成・有効化・再起動。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from argos.install.config_files import (
    copy_env_example,
)
from argos.install.host_setup import (
    uv_sync,
)
from argos.install.plan import (
    BundledService,
    InstallPlan,
)
from argos.install.system_commands import (
    CommandRunner,
    lookup_uid,
    run_user_systemctl,
    write_root_file,
)

# UID が引けないとき（初回の計画表示など）に使う、Raspberry Pi OS の最初のユーザーの UID
FALLBACK_UID = "1000"


def apply_service(service: BundledService, plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """サービス定義ごとのインストール処理を行う。"""
    project_dir = Path(plan.project_dir)
    if service.source and service.source != ".":
        source_path = project_dir / service.source
        if not source_path.exists():
            if service.bundle == "optional":
                return
            raise FileNotFoundError(f"サービスソースが見つかりません: {source_path}")
        copy_env_example(source_path, runner=runner)
        if service.kind not in ("data", "external"):
            uv_sync(source_path, runner=runner, user=plan.service_user, home=plan.service_home)
    if service.unit:
        target_dir = Path(plan.user_unit_dir) if service.kind == "user" else Path(plan.system_unit_dir)
        target_path = target_dir / Path(service.unit).name
        content = render_unit_template(Path(plan.project_dir) / service.unit, plan)
        write_root_file(target_path, content, runner=runner)
        if service.kind == "user":
            ensure_user_unit_owner(target_dir, plan, runner=runner)


def enable_service(service: BundledService, plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """既定有効のsystemdサービスをenable/startする。"""
    if not service.unit or not service.enabled_by_default:
        return
    if service.kind == "user":
        run_user_systemctl(plan.account, ["enable", "--now", Path(service.unit).name], runner=runner)
    else:
        runner(["systemctl", "enable", "--now", Path(service.unit).name], check=True)


def restart_service(service: BundledService, plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """既定有効サービスを再起動する。"""
    if not service.unit or not service.enabled_by_default:
        return
    unit_name = Path(service.unit).name
    if service.kind == "user":
        run_user_systemctl(plan.account, ["restart", unit_name], runner=runner)
    else:
        runner(["systemctl", "restart", unit_name], check=True)


def render_unit_template(template_path: Path, plan: InstallPlan) -> str:
    """systemd unitテンプレートのプレースホルダを置換する。"""
    text = template_path.read_text(encoding="utf-8")
    return (
        text.replace("@PROJECT_DIR@", plan.project_dir)
        .replace("@ARGOS_USER@", plan.service_user)
        .replace("@ARGOS_GROUP@", plan.service_group)
        .replace("@USER_HOME@", plan.service_home)
        .replace("@ARGOS_UID@", plan.service_uid or lookup_uid(plan.service_user) or FALLBACK_UID)
    )


def ensure_user_unit_owner(path: Path, plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """user unit配置先をARGOS専用ユーザーの所有にする。"""
    runner(["sudo", "chown", "-R", f"{plan.service_user}:{plan.service_group}", str(path)], check=True)


def reload_systemd(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """systemd daemon-reloadを実行する。"""
    runner(["systemctl", "daemon-reload"], check=True)
    run_user_systemctl(plan.account, ["daemon-reload"], runner=runner)
