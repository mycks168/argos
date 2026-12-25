"""インストーラが実行するコマンドの型と、サービス用のユーザーで systemd を操作する・root の場所へ書く処理。"""

from __future__ import annotations

import pwd
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypedDict, Unpack

# root が書く設定ファイルとユニットは、誰でも読めて root だけが書ける
PUBLIC_FILE_MODE = "644"

class CommandResult(Protocol):
    """コマンドの結果のうち、インストーラが読む部分。"""

    @property
    def returncode(self) -> int:
        """終了コード。"""

    @property
    def stdout(self) -> str | None:
        """標準出力。capture_output を付けなかったときは None。"""


class RunOptions(TypedDict, total=False):
    """subprocess.run の引数のうち、インストーラが使うもの。"""

    capture_output: bool
    text: bool
    env: Mapping[str, str]
    cwd: Path
    input: str


class CommandRunner(Protocol):
    """subprocess.run と同じ呼び方でコマンドを実行する関数。テストで差し替えられるよう、引数で受け取る。"""

    def __call__(self, args: Sequence[str], *, check: bool, **options: Unpack[RunOptions]) -> CommandResult:
        """コマンドを実行して結果を返す。check が真なら、失敗したとき例外にする。"""


@dataclass(frozen=True)
class ServiceAccount:
    """ARGOS のサービスを動かすユーザー。uid はユーザーを作る前は空。"""

    user: str
    group: str
    home: str
    uid: str = ""

    def resolved_uid(self) -> str:
        """uid を返す。計画を作ったあとにユーザーを作った場合に備え、空なら調べ直す。"""
        return self.uid or lookup_uid(self.user)


def lookup_uid(user: str) -> str:
    """ユーザーが存在する場合はuidを返し、未作成なら空文字を返す。"""
    try:
        return str(pwd.getpwnam(user).pw_uid)
    except KeyError:
        return ""


def user_path(home: str) -> str:
    """サービス用のユーザーの uv が見つかる PATH。sudo -u では利用者の PATH が引き継がれないため明示する。"""
    return f"{home}/.local/bin:{home}/.cargo/bin:/usr/local/bin:/usr/bin:/bin:/snap/bin"


def user_session_env(uid: str) -> list[str]:
    """サービス用のユーザーの user systemd と D-Bus へつなぐ環境変数。uid が分からなければ空。"""
    if not uid:
        return []
    return [f"XDG_RUNTIME_DIR=/run/user/{uid}", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"]


def run_user_systemctl(account: ServiceAccount, args: list[str], *, runner: CommandRunner = subprocess.run) -> None:
    """ARGOS専用ユーザーのuser systemdを操作する。"""
    session_env = user_session_env(account.resolved_uid())
    command = ["sudo", "-u", account.user, *(["env", *session_env] if session_env else []), "systemctl", "--user", *args]
    runner(command, check=True)


def write_root_file(path: Path, content: str, *, runner: CommandRunner = subprocess.run) -> None:
    """設定ファイル（systemd のユニットなど）を書き込む。権限がなければsudo installを使う。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except PermissionError:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as fp:
            fp.write(content)
            temp_path = fp.name
        try:
            runner(["sudo", "install", "-D", "-m", PUBLIC_FILE_MODE, temp_path, str(path)], check=True)
        finally:
            Path(temp_path).unlink(missing_ok=True)
