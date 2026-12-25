"""ARGOS 専用機にするための OS 側の準備（ユーザー・パッケージ・uv・グループ・linger・所有者・uv sync）。"""

from __future__ import annotations

import grp
import os
import pwd
import subprocess
from pathlib import Path

from argos.install.plan import (
    InstallPlan,
)
from argos.install.system_commands import (
    CommandRunner,
    lookup_uid,
    user_path,
    write_root_file,
)

# サービス用ユーザーの状態フォルダは、本人だけが読み書きできるようにする
PRIVATE_DIR_MODE = "700"


def bootstrap_host(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """ARGOS専用機として使うためのOS側初期設定を行う。"""
    ensure_service_user(plan, runner=runner)
    install_os_packages(plan.os_packages, runner=runner)
    ensure_uv_for_user(plan.service_user, plan.service_home, runner=runner)
    add_service_groups(plan.service_user, runner=runner)
    enable_linger(plan.service_user, runner=runner)
    if any(service.name == "argos-dashboard-kiosk" for service in plan.services):
        configure_kiosk_display(plan, runner=runner)


def configure_kiosk_display(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """LightDMでARGOS専用のXセッションへ自動ログインする。"""
    content = (
        "[Seat:*]\n"
        f"autologin-user={plan.service_user}\n"
        "autologin-user-timeout=0\n"
        "autologin-session=openbox\n"
    )
    write_root_file(Path("/etc/lightdm/lightdm.conf.d/50-argos-kiosk.conf"), content, runner=runner)


def ensure_service_user(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """ARGOS専用ユーザーがなければ作成する。"""
    if user_exists(plan.service_user):
        return
    runner(
        [
            "sudo",
            "useradd",
            "--create-home",
            "--home-dir",
            plan.service_home,
            "--shell",
            "/bin/bash",
            "--user-group",
            plan.service_user,
        ],
        check=True,
    )


def user_exists(user: str) -> bool:
    """OSユーザーが存在するか確認する。"""
    try:
        pwd.getpwnam(user)
    except KeyError:
        return False
    return True


def install_os_packages(packages: list[str], *, runner: CommandRunner = subprocess.run) -> None:
    """aptで必要なOSパッケージを導入する。"""
    if not packages:
        return
    runner(["sudo", "apt-get", "update"], check=True)
    resolved = resolve_os_packages(packages, runner=runner)
    if resolved:
        runner(["sudo", "apt-get", "install", "-y", *resolved], check=True)


def ensure_uv_for_user(user: str, home: str, *, runner: CommandRunner = subprocess.run) -> None:
    """ARGOS実行ユーザーのPATH上にuvがなければ導入する。"""
    env_args = [
        f"HOME={home}",
        f"PATH={user_path(home)}",
    ]
    check = runner(
        ["sudo", "-u", user, "env", *env_args, "sh", "-lc", "command -v uv"],
        check=False,
        capture_output=True,
        text=True,
    )
    if getattr(check, "returncode", 1) == 0:
        return
    runner(
        [
            "sudo",
            "-u",
            user,
            "env",
            *env_args,
            "sh",
            "-lc",
            "curl -LsSf https://astral.sh/uv/install.sh | sh",
        ],
        check=True,
    )


def resolve_os_packages(packages: list[str], *, runner: CommandRunner = subprocess.run) -> list[str]:
    """ディストリ差があるパッケージ候補から導入可能な名前を選ぶ。"""
    resolved: list[str] = []
    for package in packages:
        choices = [choice.strip() for choice in package.split("|") if choice.strip()]
        if len(choices) <= 1:
            resolved.extend(choices)
            continue
        selected = select_available_package(choices, runner=runner)
        if selected:
            resolved.append(selected)
    return resolved


def select_available_package(choices: list[str], *, runner: CommandRunner = subprocess.run) -> str:
    """apt-cacheで見つかった最初のパッケージ名を返す。"""
    for choice in choices:
        result = runner(["apt-cache", "show", choice], check=False, capture_output=True, text=True)
        if getattr(result, "returncode", 1) == 0:
            return choice
    return choices[0]


def add_service_groups(user: str, *, runner: CommandRunner = subprocess.run) -> None:
    """音声、画面、GPIO系デバイスへアクセスするためのグループを付与する。"""
    groups = [group for group in ("audio", "video", "input", "render", "gpio", "i2c", "spi") if group_exists(group)]
    if groups:
        runner(["sudo", "usermod", "-aG", ",".join(groups), user], check=True)


def group_exists(group: str) -> bool:
    """OSグループが存在するか確認する。"""
    try:
        grp.getgrnam(group)
    except KeyError:
        return False
    return True


def enable_linger(user: str, *, runner: CommandRunner = subprocess.run) -> None:
    """ログイン前からuser serviceを動かすためlingerを有効化する。"""
    runner(["sudo", "loginctl", "enable-linger", user], check=True)
    uid = lookup_uid(user)
    if uid:
        runner(["sudo", "systemctl", "start", f"user@{uid}.service"], check=True)


def ensure_project_owner(project_dir: Path, user: str, group: str, *, runner: CommandRunner = subprocess.run) -> None:
    """systemd実行ユーザーが状態ファイルや仮想環境を書けるよう所有者を揃える。"""
    runner(["sudo", "chown", "-R", f"{user}:{group}", str(project_dir)], check=True)


def remove_inaccessible_venv(project_dir: Path, user: str, *, runner: CommandRunner = subprocess.run) -> None:
    """サービスユーザーが使えない起動用venvを同期前に破棄する。"""
    venv_dir = project_dir / ".venv"
    python = venv_dir / "bin" / "python"
    if not venv_dir.exists():
        return
    check = runner(
        ["sudo", "-u", user, "test", "-x", str(python)],
        check=False,
        capture_output=True,
        text=True,
    )
    if getattr(check, "returncode", 0) == 0:
        return
    runner(["sudo", "rm", "-rf", str(venv_dir)], check=True)


def ensure_service_home_dirs(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """user serviceやChromiumが使うホーム配下ディレクトリの所有者を揃える。"""
    home = Path(plan.service_home)
    for path in (home / ".config", home / ".local", home / ".cache"):
        runner(["sudo", "install", "-d", "-o", plan.service_user, "-g", plan.service_group, "-m", PRIVATE_DIR_MODE, str(path)], check=True)
        runner(["sudo", "chown", "-R", f"{plan.service_user}:{plan.service_group}", str(path)], check=True)


def uv_sync(
    directory: Path,
    *,
    runner: CommandRunner = subprocess.run,
    user: str | None = None,
    home: str | None = None,
    extras: tuple[str, ...] = (),
) -> None:
    """指定ディレクトリでuv syncを実行する。"""
    if not (directory / "pyproject.toml").exists():
        return
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    if home:
        env["HOME"] = home
    command = ["uv", "sync"]
    for extra in extras:
        command.extend(("--extra", extra))
    if user:
        home_value = home or str(Path("/home") / user)
        command = [
            "sudo",
            "-u",
            user,
            "env",
            f"HOME={home_value}",
            f"PATH={user_path(home_value)}",
            *command,
        ]
    runner(command, cwd=directory, check=True, env=env)
