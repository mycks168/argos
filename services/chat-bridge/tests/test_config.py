"""設定の読み込みと、誤りの検出のテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import CONFIG_TEXT, write_private

from chat_bridge.config import ConfigError, load_config, load_secrets


def test_reads_valid_config_and_secrets(config_directory: Path) -> None:
    """正しい設定とトークンを読む。"""
    config = load_config(config_directory / "config.yaml")
    assert (config.api_port, config.destinations[0].name, config.members[0].name) == (8771, "家族", "花子")
    assert load_secrets(config_directory / "secrets.env", config.bots)["HOME_BOT_TOKEN"] == "bot-token"


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("name: 花子", "name: 家族", "宛先とメンバーの名前が重複"),
        ("bot: home", "bot: none", "bots にないボット"),
        ('"100"', "100", "channel_id"),
        ("type: discord, token_env", "type: slack, token_env", "type"),
        ('[{type: discord, user_id: "200"}]', '[{type: discord, user_id: "1"}, {type: discord, user_id: "2"}]', "typeが重複"),
        ("bots:", "extra: 1\nbots:", "extra"),
        ("bots:", "bots: [", "設定に誤り"),
    ],
)
def test_rejects_wrong_config(tmp_path: Path, before: str, after: str, reason: str) -> None:
    """つじつまの合わない設定は、理由を付けてはじく。"""
    path = write_private(tmp_path / "config.yaml", CONFIG_TEXT.replace(before, after))
    with pytest.raises(ConfigError, match=reason):
        load_config(path)


def test_rejects_unreadable_or_open_files(config_directory: Path) -> None:
    """ないファイルと、ほかの利用者も読めるファイルをはじく。"""
    with pytest.raises(ConfigError, match="読めません"):
        load_config(config_directory / "none.yaml")
    (config_directory / "secrets.env").chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        load_secrets(config_directory / "secrets.env", ())


def test_rejects_empty_token(config_directory: Path) -> None:
    """空のトークンは、項目名を示してはじく。"""
    write_private(config_directory / "secrets.env", "CHAT_BRIDGE_API_TOKEN=x\nHOME_BOT_TOKEN=\n")
    config = load_config(config_directory / "config.yaml")
    with pytest.raises(ConfigError, match="HOME_BOT_TOKEN$"):
        load_secrets(config_directory / "secrets.env", config.bots)
