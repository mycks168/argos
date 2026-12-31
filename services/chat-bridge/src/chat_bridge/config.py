"""設定ファイルとトークンのファイルを読み、つじつまを確かめる。"""

from __future__ import annotations

import stat
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import time
from pathlib import Path
from typing import Annotated, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

API_TOKEN_NAME = "CHAT_BRIDGE_API_TOKEN"
ARGOS_TOKEN_NAME = "ARGOS_DASHBOARD_TOKEN"
DEFAULT_ARGOS_URL = "http://127.0.0.1:8765"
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


class Slot(_Section):
    """ボットへの相談に答える、ARGOS 本体のスロット。"""

    name: Name
    provider: Name


class Bot(_Section):
    """チャットに参加するボット。token_env は、トークンを書いた secrets.env の項目名。

    slot を書くと、allowed_members に書いた人の相談に答える。書かなければ相談を受けない。
    """

    name: Name
    type: Literal["discord"]
    token_env: Name
    slot: Slot | None = None
    allowed_members: tuple[Name, ...] = ()


class Destination(_Section):
    """宛先になるチャンネル。bot が投稿する。is_read_aloud なら、書かれたものを ARGOS が読み上げる。"""

    name: Name
    bot: Name
    channel_id: ChatId
    is_read_aloud: bool = False


class Account(_Section):
    """メンバーのチャットのアカウント。"""

    type: Literal["discord"]
    user_id: ChatId


class Member(_Section):
    """個人への宛先になる人。message_bot がダイレクトメッセージを送る。aliases は、name のほかに宛先として使える呼び方。"""

    name: Name
    aliases: tuple[Name, ...] = ()
    accounts: tuple[Account, ...] = Field(min_length=1)
    message_bot: Name


class PeerBot(_Section):
    """ほかの機械で動く ARGOS のボット。読み上げるチャンネルに書いた知らせを、声で読む。"""

    name: Name
    type: Literal["discord"]
    user_id: ChatId


class QuietHours(_Section):
    """声に出さない時間帯。end が start より早ければ、日付をまたぐ。"""

    start: time
    end: time

    def contains(self, moment: time) -> bool:
        """その時刻が時間帯に入るかを返す。終わりの時刻は含まない。"""
        if self.start <= self.end:
            return self.start <= moment < self.end
        return moment >= self.start or moment < self.end


class BridgeConfig(_Section):
    """config.yaml の全体。"""

    api_port: int = Field(default=DEFAULT_API_PORT, ge=1, le=65535)
    argos_url: Annotated[str, StringConstraints(pattern=r"^https?://\S+$")] = DEFAULT_ARGOS_URL
    bots: tuple[Bot, ...] = Field(min_length=1)
    destinations: tuple[Destination, ...] = ()
    members: tuple[Member, ...] = ()
    peer_bots: tuple[PeerBot, ...] = ()
    quiet_hours: tuple[QuietHours, ...] = ()

    def is_receiving(self, bot: Bot) -> bool:
        """投稿を受け取る必要があるボットかを返す。"""
        return bot.slot is not None or bool(self.read_aloud_channel_ids(bot))

    def read_aloud_channel_ids(self, bot: Bot) -> frozenset[str]:
        """このボットが受け取って、読み上げに回すチャンネルの番号を返す。"""
        return frozenset(item.channel_id for item in self.destinations if item.is_read_aloud and item.bot == bot.name)

    def token_names(self) -> list[str]:
        """secrets.env に要る項目名を返す。"""
        needs_argos = any(self.is_receiving(bot) for bot in self.bots)
        return [API_TOKEN_NAME, *([ARGOS_TOKEN_NAME] if needs_argos else []), *(bot.token_env for bot in self.bots)]

    @model_validator(mode="after")
    def _check_references(self) -> BridgeConfig:
        """名前とトークンの重複と、ないボットへの参照をはじく。"""
        _reject_duplicates("ボットの名前", (bot.name for bot in self.bots))
        _reject_duplicates("ボットの token_env", (bot.token_env for bot in self.bots))
        called_names = [name for member in self.members for name in (member.name, *member.aliases)]
        _reject_duplicates("宛先とメンバーの名前・呼び方", [*(item.name for item in self.destinations), *called_names])
        used_bots = {item.bot for item in self.destinations} | {member.message_bot for member in self.members}
        if missing := sorted(used_bots - {bot.name for bot in self.bots}):
            raise ValueError(f"bots にないボットを指定しています: {', '.join(missing)}")
        for member in self.members:
            _reject_duplicates(f"{member.name} のアカウントの type", (account.type for account in member.accounts))
        return self

    @model_validator(mode="after")
    def _check_receiving(self) -> BridgeConfig:
        """読み上げと相談の設定で、二重に読む・別の人に答えることになる書き方をはじく。"""
        _reject_duplicates("ボットの slot", (f"{bot.slot.name} ({bot.slot.provider})" for bot in self.bots if bot.slot))
        _reject_duplicates("読み上げるチャンネル", (item.channel_id for item in self.destinations if item.is_read_aloud))
        accounts = [account.user_id for member in self.members for account in member.accounts]
        _reject_duplicates("アカウントの番号", [*accounts, *(peer.user_id for peer in self.peer_bots)])
        allowed = {name for bot in self.bots for name in bot.allowed_members}
        if missing := sorted(allowed - {member.name for member in self.members}):
            raise ValueError(f"members にない人を allowed_members に指定しています: {', '.join(missing)}")
        if unused := [bot.name for bot in self.bots if bot.allowed_members and bot.slot is None]:
            raise ValueError(f"allowed_members には slot も必要です: {', '.join(unused)}")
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


def load_secrets(path: Path, required: Iterable[str]) -> Mapping[str, str]:
    """トークンのファイルを読む。required の項目が1つでも空なら ConfigError。"""
    _read_private_text(path)
    values = {name: value.strip() for name, value in dotenv_values(path, interpolate=False).items() if value}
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
