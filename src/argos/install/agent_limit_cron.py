"""利用枠の更新（agent-limit）を、サービス用のユーザーの cron へ登録する。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from argos.install.plan import (
    InstallPlan,
)
from argos.install.system_commands import CommandRunner, user_path

# 利用枠の更新は5分ごと。Claude Code の制限表示が変わる早さに合わせる
AGENT_LIMIT_CRON_SCHEDULE = "*/5 * * * *"
AGENT_LIMIT_CRON_MARKER = "# ARGOS agent-limit updater"


def ensure_agent_limit_cron(plan: InstallPlan, *, runner: CommandRunner = subprocess.run) -> None:
    """agent-limit更新ジョブをARGOS専用ユーザーのcrontabへ登録する。"""
    project_dir = Path(plan.project_dir)
    updater = project_dir / "services" / "agent-limit" / "update_limits.py"
    if not updater.exists():
        return
    current = runner(
        ["sudo", "-u", plan.service_user, "crontab", "-l"],
        check=False,
        capture_output=True,
        text=True,
    )
    existing = getattr(current, "stdout", "") or ""
    if AGENT_LIMIT_CRON_MARKER in existing:
        return
    command = (
        f"{AGENT_LIMIT_CRON_SCHEDULE} cd {project_dir / 'services' / 'agent-limit'} "
        f"&& /usr/bin/env HOME={plan.service_home} "
        f"PATH={user_path(plan.service_home)} "
        "uv run python update_limits.py "
        ">/tmp/argos-agent-limit-update.log 2>&1"
    )
    content = existing.rstrip()
    if content:
        content += "\n"
    content += f"{AGENT_LIMIT_CRON_MARKER}\n{command}\n"
    runner(["sudo", "-u", plan.service_user, "crontab", "-"], check=True, input=content, text=True)


def try_ensure_agent_limit_cron(
    plan: InstallPlan,
    *,
    runner: CommandRunner = subprocess.run,
    output_func: Callable[[str], None] = print,
) -> None:
    """cron登録に失敗しても残りのインストール処理は継続する。"""
    try:
        ensure_agent_limit_cron(plan, runner=runner)
    except (OSError, subprocess.CalledProcessError) as exc:
        output_func(f"警告: agent-limitのcron登録に失敗しました。後で手動確認してください: {exc}")
