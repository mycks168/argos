"""会話スロットの読み込みで、書き方の誤りを例外にするテスト。"""

from __future__ import annotations

import json

import pytest

from argos.config.agent_slot_loading import load_agent_slots


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("{broken", "YAMLの配列"),
        ("[]", "1件以上"),
        ('{"name": "a"}', "1件以上"),
        ('["a"]', "テーブル"),
        ('[{"name": ""}]', "nameと有効なtype"),
        ('[{"name": "a", "type": "other"}]', "nameと有効なtype"),
        ('[{"name": "a", "type": "remote", "url": "http://x"}]', "remote_provider"),
        ('[{"name": "a", "extra_args": "-v"}]', "文字列の配列"),
        ('[{"name": "a", "is_private": true}]', "is_private"),
    ],
)
def test_invalid_unified_slots_raise(monkeypatch: pytest.MonkeyPatch, raw: str, message: str) -> None:
    """配列でない・空・名前や種類が足りない・追加引数の形が違うスロットは受け付けない。"""
    monkeypatch.setenv("ARGOS_AGENT_SLOTS_JSON", raw)
    with pytest.raises(ValueError, match=message):
        load_agent_slots("codex")


def test_remote_slot_keeps_connection_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """リモートスロットは接続先を cwd にも入れ、末尾のスラッシュを落とす。"""
    slot = {"name": "書斎", "type": "remote", "url": "http://host/", "remote_name": "作業", "remote_provider": "claude"}
    monkeypatch.setenv("ARGOS_AGENT_SLOTS_JSON", json.dumps([slot]))
    (loaded,) = load_agent_slots("codex")
    assert (loaded.provider, loaded.cwd, loaded.remote_url) == ("remote", "http://host", "http://host")


def test_empty_extra_args_are_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """追加引数の空文字は捨て、書かなければ空にする。"""
    slots = [{"name": "a", "extra_args": ["-v", ""]}, {"name": "b", "extra_args": None}]
    monkeypatch.setenv("ARGOS_AGENT_SLOTS_JSON", json.dumps(slots))
    first, second = load_agent_slots("codex")
    assert (first.extra_args, second.extra_args) == (("-v",), ())


def test_private_slots_are_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """is_private を書いたスロットだけを非公開にする。"""
    monkeypatch.setenv("ARGOS_AGENT_SLOTS_JSON", json.dumps([{"name": "a"}, {"name": "b", "is_private": True}]))
    assert [slot.is_private for slot in load_agent_slots("codex")] == [False, True]
