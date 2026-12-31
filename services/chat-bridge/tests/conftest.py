"""テストで共通に使う設定ファイルと、偽の接続部品。"""

from __future__ import annotations

from pathlib import Path

import pytest

from chat_bridge.port import SendTarget

CONFIG_TEXT = """
bots:
  - {name: home, type: discord, token_env: HOME_BOT_TOKEN}
destinations:
  - {name: 家族, bot: home, channel_id: "100"}
members:
  - {name: 花子, accounts: [{type: discord, user_id: "200"}], message_bot: home}
"""
SECRETS_TEXT = "CHAT_BRIDGE_API_TOKEN=api-token\nHOME_BOT_TOKEN=bot-token\n"


class FakeConnector:
    """投稿を残すだけの接続部品。failure を入れると、投稿で失敗する。"""

    def __init__(self) -> None:
        """何も投稿していない状態で始める。"""
        self.sent: list[tuple[SendTarget, str]] = []
        self.failure: Exception | None = None
        self.is_open = False

    async def open(self) -> None:
        """ログインしたことにする。"""
        self.is_open = True

    async def close(self) -> None:
        """閉じたことにする。"""
        self.is_open = False

    async def send(self, target: SendTarget, text: str) -> str:
        """投稿を残し、番号を返す。"""
        if self.failure is not None:
            raise self.failure
        self.sent.append((target, text))
        return "300"


def write_private(path: Path, text: str) -> Path:
    """本人だけが読めるファイルを書く。"""
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.fixture
def config_directory(tmp_path: Path) -> Path:
    """正しい設定とトークンが入ったフォルダ。"""
    write_private(tmp_path / "config.yaml", CONFIG_TEXT)
    write_private(tmp_path / "secrets.env", SECRETS_TEXT)
    return tmp_path


@pytest.fixture
def connector() -> FakeConnector:
    """偽の接続部品。"""
    return FakeConnector()
