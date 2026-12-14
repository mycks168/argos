"""車のスマホ で動く argos-android の受け口（IF-06）へ指示を送る。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from http_json import HttpJsonError, request_json
from trip_state import KnownPlace

URL_ENV = "ARGOS_ANDROID_URL"
TOKEN_FILE_ENV = "ARGOS_ANDROID_TOKEN_FILE"
DEFAULT_TOKEN_FILE = "~/.config/argos/android-control.token"
COMMAND_PATH = "/api/command"
TIMEOUT_SECONDS = 10.0
# car_navi はアプリがスマホで場所を調べ（1か所 5 秒まで、5 か所）、ナビ送りの受付（10 秒まで）を待つ。
CAR_NAVI_TIMEOUT_SECONDS = 40.0

PlaceField = dict[str, str | float]
FieldValue = str | list[str] | PlaceField | list[PlaceField]


@dataclass(frozen=True)
class Endpoint:
    """受け口の URL とトークン。"""

    url: str
    token: str


@dataclass(frozen=True)
class AppCommand:
    """アプリへの指示1件。fields は command 以外の引数。"""

    name: str
    fields: Mapping[str, FieldValue] = field(default_factory=dict)

    def to_json(self) -> dict[str, FieldValue]:
        """送信する JSON の形にする。"""
        return {"command": self.name, **self.fields}


@dataclass(frozen=True)
class CommandResult:
    """アプリの応答。できなかったときは reason に理由が入る。

    places は car_navi でアプリが場所を決めた地点（通る順、最後が目的地）。addresses は、その住所（同じ順）。
    """

    ok: bool
    reason: str
    places: tuple[KnownPlace, ...] = ()
    addresses: tuple[str, ...] = ()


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


def send(endpoint: Endpoint, command: AppCommand, timeout_seconds: float = TIMEOUT_SECONDS) -> CommandResult:
    """指示を送り、応答を返す。つながらないときも理由つきの失敗として返す。"""
    try:
        reply = request_json(endpoint.url + COMMAND_PATH, timeout_seconds,
                             body=command.to_json(), token=endpoint.token)
    except HttpJsonError as failure:
        return CommandResult(False, f"車の端末につながりません（{failure}）")
    if not isinstance(reply, dict):
        return CommandResult(False, "車の端末の応答の形が違います")
    try:
        places, addresses = _places(reply.get("places"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return CommandResult(False, "車の端末の応答の地点の形が違います")
    return CommandResult(reply.get("ok") is True, str(reply.get("reason") or ""), places, addresses)


def _places(raw: object) -> tuple[tuple[KnownPlace, ...], tuple[str, ...]]:
    """応答の places を、場所の決まった地点と住所にする。無ければ空。"""
    if not isinstance(raw, list):
        return (), ()
    places = tuple(KnownPlace(str(item["name"]), float(item["latitude"]), float(item["longitude"])) for item in raw)
    return places, tuple(str(item.get("address") or "") for item in raw)
