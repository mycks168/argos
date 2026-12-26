"""config.yaml と同梱サービスの .env の準備、API のトークンの生成と共有、ファイルの権限。"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import subprocess
from pathlib import Path

from argos.install.system_commands import CommandRunner
from argos.yaml_config import load_yaml_environment, write_yaml_from_environment

PLACEHOLDER_TOKENS = {"", "change-me", "changeme", "change_me"}
# Bearer トークンの乱数の長さ。token_urlsafe で約43文字になる
TOKEN_BYTES = 32
# トークンを含むファイルは所有者だけが読み書きできるようにする
SECRET_FILE_MODE = 0o600
SECRET_FILE_MODE_TEXT = "600"


def copy_env_example(
    directory: Path,
    *,
    runner: CommandRunner = subprocess.run,
    user: str | None = None,
    home: str | None = None,
) -> None:
    """`.env` がなければ `.env.example` から作成する。"""
    env_path = directory / ".env"
    example_path = directory / ".env.example"
    if env_path.exists() or not example_path.exists():
        return
    if user:
        env = os.environ.copy()
        if home:
            env["HOME"] = home
        runner(["sudo", "-u", user, "cp", str(example_path), str(env_path)], check=True, env=env)
        runner(["sudo", "-u", user, "chmod", SECRET_FILE_MODE_TEXT, str(env_path)], check=True, env=env)
        return
    shutil.copyfile(example_path, env_path)
    restrict_env_permissions(env_path)


def ensure_config_file(project_dir: Path) -> Path:
    """共通設定を既存YAML、旧env、またはサンプルの順で準備する。"""
    config_path = project_dir / "config.yaml"
    if config_path.exists():
        restrict_config_permissions(config_path)
        return config_path
    env_path = project_dir / ".env"
    if env_path.is_file():
        write_yaml_from_environment(read_env_values(env_path), config_path)
        return config_path
    example_path = project_dir / "config.yaml.example"
    if not example_path.is_file():
        raise FileNotFoundError(f"設定サンプルが見つかりません: {example_path}")
    shutil.copyfile(example_path, config_path)
    restrict_config_permissions(config_path)
    return config_path


def ensure_core_config_defaults(config_path: Path) -> None:
    """共通設定に不足しているAPI認証トークンを補完する。"""
    values = load_yaml_environment(config_path)
    changed = ensure_dashboard_token(values)
    changed = ensure_agent_runner_token(values) or changed
    if changed:
        write_yaml_from_environment(values, config_path)
    restrict_config_permissions(config_path)


def ensure_dashboard_token(values: dict[str, str]) -> bool:
    """ダッシュボード更新API用Bearerトークンが空なら生成する。"""
    if values.get("ARGOS_DASHBOARD_TOKEN", "").strip():
        return False
    values["ARGOS_DASHBOARD_TOKEN"] = secrets.token_urlsafe(TOKEN_BYTES)
    return True


def ensure_agent_runner_token(values: dict[str, str]) -> bool:
    """Agent Runner API用Bearerトークンが空なら生成する。

    トークンが空のままだとRunner APIは認証なしで全リクエストを受け付ける。
    ARGOS本体とRunnerは同じconfig.yamlを読むため、生成するだけで両者に共有される。
    """
    if values.get("ARGOS_AGENT_RUNNER_TOKEN", "").strip():
        return False
    values["ARGOS_AGENT_RUNNER_TOKEN"] = secrets.token_urlsafe(TOKEN_BYTES)
    return True


def restrict_env_permissions(env_path: Path) -> None:
    """Bearerトークンを含む.envを所有者のみ読み書き可能にする。"""
    # 所有者以外が実行した場合などは権限変更をあきらめ、インストールは続行する
    with contextlib.suppress(OSError):
        env_path.chmod(SECRET_FILE_MODE)


def restrict_config_permissions(config_path: Path) -> None:
    """Bearerトークンを含む共通設定を所有者だけが読めるようにする。"""
    # bootstrap途中では所有者が異なる場合があるため、後続のchown処理へ委ねる
    with contextlib.suppress(OSError):
        config_path.chmod(SECRET_FILE_MODE)


def ensure_tts_filter_shared_token(project_dir: Path) -> bool:
    """ARGOS本体とtts-filter APIのBearerトークンを同じ値に揃える。"""
    return share_token_with_service(project_dir, "tts-filter", "TTS_FILTER_BEARER_TOKEN")


def ensure_reminder_dashboard_token(project_dir: Path) -> bool:
    """ARGOS本体とargos-reminderのダッシュボードBearerトークンを揃える。"""
    return share_token_with_service(project_dir, "argos-reminder", "ARGOS_DASHBOARD_TOKEN")


def share_token_with_service(project_dir: Path, service_dir: str, key: str) -> bool:
    """config.yaml と同梱サービスの .env で、同じ名前のトークンを同じ値に揃える。"""
    config_path = project_dir / "config.yaml"
    service_env = project_dir / "services" / service_dir / ".env"
    if not config_path.exists() or not service_env.exists():
        return False

    app_values = load_yaml_environment(config_path)
    service_values = read_env_values(service_env)
    app_token = app_values.get(key, "").strip()
    service_token = service_values.get(key, "").strip()
    token = select_shared_token(app_token, service_token)

    changed = False
    if app_token != token:
        app_values[key] = token
        write_yaml_from_environment(app_values, config_path)
        changed = True
    if service_token != token:
        service_values[key] = token
        write_env_values(service_env, service_values)
        changed = True
    restrict_config_permissions(config_path)
    restrict_env_permissions(service_env)
    return changed


def select_shared_token(app_token: str, service_token: str) -> str:
    """既存設定から共有Bearerトークンを選び、未設定なら生成する。"""
    if is_real_token(app_token):
        return app_token
    if is_real_token(service_token):
        return service_token
    return secrets.token_urlsafe(TOKEN_BYTES)


def is_real_token(value: str) -> bool:
    """空値やサンプル値ではないBearerトークンか判定する。"""
    return value.strip().lower() not in PLACEHOLDER_TOKENS


def read_env_values(path: Path) -> dict[str, str]:
    """envファイルからKEY=VALUE形式の値を読む。"""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key and key[0].isalpha():
            values[key] = value
    return values


def write_env_values(path: Path, values: dict[str, str]) -> None:
    """既存のコメントを残しつつenvファイルへ値を書き戻す。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    written: set[str] = set()
    output: list[str] = []
    for line in lines:
        if not line or line.lstrip().startswith("#") or "=" not in line:
            output.append(line)
            continue
        key, _value = line.split("=", 1)
        if key in values and key and key[0].isalpha():
            output.append(f"{key}={values[key]}")
            written.add(key)
        else:
            output.append(line)
    for key in sorted(set(values) - written):
        output.append(f"{key}={values[key]}")
    path.write_text("\n".join(output) + "\n", encoding="utf-8")


def migrate_config(project_dir: Path) -> Path:
    """既存.envだけをconfig.yamlへ安全に移行する。"""
    env_path = project_dir / ".env"
    config_path = project_dir / "config.yaml"
    if not env_path.is_file():
        raise FileNotFoundError(f"移行元が見つかりません: {env_path}")
    if config_path.exists():
        raise FileExistsError(f"既存設定は上書きしません: {config_path}")
    write_yaml_from_environment(read_env_values(env_path), config_path)
    return config_path
