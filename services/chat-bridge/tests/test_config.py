"""設定の読み込みと、誤りの検出のテスト。"""

from __future__ import annotations

from datetime import time
from pathlib import Path

import pytest
from conftest import CONFIG_TEXT, RECEIVING_CONFIG_TEXT, write_private

from chat_bridge.config import ConfigError, QuietHours, load_config, load_secrets


def test_reads_valid_config_and_secrets(config_directory: Path) -> None:
    """正しい設定とトークンを読む。"""
    config = load_config(config_directory / "config.yaml")
    assert (config.api_port, config.destinations[0].name, config.members[0].name) == (8771, "家族", "花子")
    assert load_secrets(config_directory / "secrets.env", config.token_names())["HOME_BOT_TOKEN"] == "bot-token"


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("name: 花子", "name: 家族", "宛先とメンバーの名前・呼び方が重複"),
        ("aliases: [お母さん]", "aliases: [家族]", "名前・呼び方が重複"),
        ("aliases: [お母さん]", "aliases: [花子]", "名前・呼び方が重複"),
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


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("allowed_members: [花子]", "allowed_members: [次郎]", "members にない人"),
        ("    slot: {name: 家, provider: antigravity}\n", "", "slot も必要"),
        ("\nmembers:", '\n  - {name: 別名, bot: home, channel_id: "100", is_read_aloud: true}\nmembers:', "読み上げるチャンネル"),
        ('user_id: "2"}', 'user_id: "200"}', "アカウントの番号が重複"),
        (
            "destinations:",
            "  - {name: sub, type: discord, token_env: SUB, slot: {name: 家, provider: antigravity}}\ndestinations:",
            "slotが重複",
        ),
        ("peer_bots:", "argos_url: localhost\npeer_bots:", "argos_url"),
    ],
)
def test_rejects_wrong_receiving_config(tmp_path: Path, before: str, after: str, reason: str) -> None:
    """二重に読む・別の人に答えることになる設定は、理由を付けてはじく。"""
    text = RECEIVING_CONFIG_TEXT.replace(before, after, 1)
    assert text != RECEIVING_CONFIG_TEXT
    with pytest.raises(ConfigError, match=reason):
        load_config(write_private(tmp_path / "config.yaml", text))


def test_argos_token_is_needed_only_for_receiving(tmp_path: Path) -> None:
    """本体のトークンは、投稿を受け取るときだけ求める。"""
    sending = load_config(write_private(tmp_path / "config.yaml", CONFIG_TEXT))
    assert "ARGOS_DASHBOARD_TOKEN" not in sending.token_names()
    receiving = load_config(write_private(tmp_path / "config.yaml", RECEIVING_CONFIG_TEXT))
    assert "ARGOS_DASHBOARD_TOKEN" in receiving.token_names()


@pytest.mark.parametrize(
    ("start", "end", "moment", "expected"),
    [(23, 6, 23, True), (23, 6, 5, True), (23, 6, 6, False), (13, 15, 14, True), (13, 15, 15, False)],
)
def test_quiet_hours_can_cross_midnight(start: int, end: int, moment: int, expected: bool) -> None:
    """声に出さない時間帯は、日付をまたげる。終わりの時刻は含まない。"""
    assert QuietHours(start=time(start), end=time(end)).contains(time(moment)) is expected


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
        load_secrets(config_directory / "secrets.env", config.token_names())
