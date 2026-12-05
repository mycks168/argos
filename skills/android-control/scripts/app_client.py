"""車の Galaxy で動く argos-android の受け口（IF-06）へ指示を送る。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from http_json import HttpJsonError, request_json

URL_ENV = "ARGOS_ANDROID_URL"
TOKEN_FILE_ENV = "ARGOS_ANDROID_TOKEN_FILE"
DEFAULT_TOKEN_FILE = "~/.config/argos/android-control.token"
COMMAND_PATH = "/api/command"
TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Endpoint:
    """受け口の URL とトークン。"""

    url: str
    token: str


@dataclass(frozen=True)
class AppCommand:
    """アプリへの指示1件。fields は command 以外の引数。"""

    name: str
    fields: Mapping[str, str | list[str]] = field(default_factory=dict)

    def to_json(self) -> dict[str, str | list[str]]:
        """送信する JSON の形にする。"""
        return {"command": self.name, **self.fields}


@dataclass(frozen=True)
class CommandResult:
    """アプリの応答。できなかったときは reason に理由が入る。"""

    ok: bool
    reason: str


class EndpointError(Exception):
    """受け口の設定が足りない。"""


def load_endpoint(environ: Mapping[str, str]) -> Endpoint:
    """URL は環境変数、トークンは ~/.config 以下のファイルから読む。"""
    url = environ.get(URL_ENV, "").strip().rstrip("/")
    if not url:
        raise EndpointError(f"車の端末の URL（{URL_ENV}）が設定されていません")
    token_path = Path(environ.get(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE).expanduser()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as failure:
        raise EndpointError(f"車の端末のトークン（{token_path}）を読めません: {failure}") from failure
    if not token:
        raise EndpointError(f"車の端末のトークン（{token_path}）が空です")
    return Endpoint(url, token)


def send(endpoint: Endpoint, command: AppCommand) -> CommandResult:
    """指示を送り、応答を返す。つながらないときも理由つきの失敗として返す。"""
    try:
        reply = request_json(endpoint.url + COMMAND_PATH, TIMEOUT_SECONDS,
                             body=command.to_json(), token=endpoint.token)
    except HttpJsonError as failure:
        return CommandResult(False, f"車の端末につながりません（{failure}）")
    if not isinstance(reply, dict):
        return CommandResult(False, "車の端末の応答の形が違います")
    return CommandResult(reply.get("ok") is True, str(reply.get("reason") or ""))
