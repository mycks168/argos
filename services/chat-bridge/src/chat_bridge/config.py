"""設定ファイルとトークンのファイルを読み、つじつまを確かめる。"""

from __future__ import annotations

import stat
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

API_TOKEN_NAME = "CHAT_BRIDGE_API_TOKEN"
DEFAULT_API_PORT = 8771
OTHERS_PERMISSION_BITS = stat.S_IRWXG | stat.S_IRWXO

# 本体のツールの選択肢として使うため、その上限（40文字）に合わせる。
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
# YAML で引用符を忘れて数値になると、桁の大きい番号を取り違えても気づきにくいので、文字列だけを受ける。
ChatId = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9]{1,20}$")]


class ConfigError(Exception):
    """設定に誤りがある。直すまで起動できない。"""


class _Section(BaseModel):
    """設定の1項目。書き間違いに気づけるよう、知らない項目をはじく。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Bot(_Section):
    """チャットに参加するボット。token_env は、トークンを書いた secrets.env の項目名。"""

    name: Name
    type: Literal["discord"]
    token_env: Name


class Destination(_Section):
    """宛先になるチャンネル。bot が投稿する。"""

    name: Name
    bot: Name
    channel_id: ChatId


class Account(_Section):
    """メンバーのチャットのアカウント。"""

    type: Literal["discord"]
    user_id: ChatId


class Member(_Section):
    """個人への宛先になる人。message_bot がダイレクトメッセージを送る。"""

    name: Name
    accounts: tuple[Account, ...] = Field(min_length=1)
    message_bot: Name


class BridgeConfig(_Section):
    """config.yaml の全体。"""

    api_port: int = Field(default=DEFAULT_API_PORT, ge=1, le=65535)
    bots: tuple[Bot, ...] = Field(min_length=1)
    destinations: tuple[Destination, ...] = ()
    members: tuple[Member, ...] = ()

    @model_validator(mode="after")
    def _check_references(self) -> BridgeConfig:
        """名前とトークンの重複と、ないボットへの参照をはじく。"""
        _reject_duplicates("ボットの名前", (bot.name for bot in self.bots))
        _reject_duplicates("ボットの token_env", (bot.token_env for bot in self.bots))
        destination_names = [item.name for item in self.destinations] + [member.name for member in self.members]
        _reject_duplicates("宛先とメンバーの名前", destination_names)
        used_bots = {item.bot for item in self.destinations} | {member.message_bot for member in self.members}
        if missing := sorted(used_bots - {bot.name for bot in self.bots}):
            raise ValueError(f"bots にないボットを指定しています: {', '.join(missing)}")
        for member in self.members:
            _reject_duplicates(f"{member.name} のアカウントの type", (account.type for account in member.accounts))
        return self


def _reject_duplicates(label: str, values: Iterable[str]) -> None:
    """同じ値が2回以上あれば ValueError にする。"""
    if repeated := sorted(value for value, count in Counter(values).items() if count > 1):
        raise ValueError(f"{label}が重複しています: {', '.join(repeated)}")


def load_config(path: Path) -> BridgeConfig:
    """設定ファイルを読む。"""
    try:
        return BridgeConfig.model_validate(yaml.safe_load(_read_private_text(path)))
    except (yaml.YAMLError, ValidationError) as failure:
        raise ConfigError(f"設定に誤りがあります（{path}）: {failure}") from failure


def load_secrets(path: Path, bots: Iterable[Bot]) -> Mapping[str, str]:
    """トークンのファイルを読む。API とボットのトークンが1つでも空なら ConfigError。"""
    _read_private_text(path)
    values = {name: value.strip() for name, value in dotenv_values(path, interpolate=False).items() if value}
    required = [API_TOKEN_NAME, *(bot.token_env for bot in bots)]
    if missing := [name for name in required if not values.get(name)]:
        raise ConfigError(f"トークンが書かれていません（{path}）: {', '.join(missing)}")
    return values


def _read_private_text(path: Path) -> str:
    """ほかの利用者が読めないファイルであることを確かめて読む。"""
    try:
        if path.stat().st_mode & OTHERS_PERMISSION_BITS:
            raise ConfigError(f"ほかの利用者も読める権限になっています。chmod 600 {path} で直してください")
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as failure:
        raise ConfigError(f"ファイルを読めません（{path}）: {failure}") from failure
