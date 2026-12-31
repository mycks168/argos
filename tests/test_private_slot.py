"""非公開のスロットと、チャットから届いた相談（relay）のテスト。"""

from __future__ import annotations

import logging
import urllib.error
from dataclasses import replace

import pytest
from test_app import _patch_app, _settings
from test_terminal_api import FakeTerminalHandler, _request, _start_server

from argos.config.agent_slot import AgentSlot
from argos.core.app import ArgosApp
from argos.services.dashboard.state import DashboardState

PRIVATE_SLOT = AgentSlot("花子", "antigravity", "/tmp", is_private=True)


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> ArgosApp:
    """ふつうのスロットと、非公開のスロットを1つずつ持つ ARGOS。"""
    _patch_app(monkeypatch)
    slots = (AgentSlot("作業", "codex", "/tmp", ptt_cycle=False), PRIVATE_SLOT)
    built = ArgosApp(replace(_settings(), agent_slots=slots))
    monkeypatch.setattr(built._agent, "ask_slot_stream", lambda _name, _provider, _text: iter(["ひみつの", "答え"]))
    return built


def _notices(app: ArgosApp) -> list[object]:
    """通知欄の中身を返す。"""
    return app._dashboard_state.snapshot()["notifications"]


def test_private_slot_is_hidden_from_screens(app: ArgosApp) -> None:
    """一覧・履歴・選択・巡回のどこからも、非公開のスロットにたどり着けない。"""
    gateway = app._terminal_gateway
    assert [slot["name"] for slot in gateway.list_slots()["slots"]] == ["作業"]
    assert [slot["name"] for slot in app._dashboard_state.snapshot()["slots"]] == ["作業"]
    assert gateway.previous_slot()["current"]["name"] == "作業"
    with pytest.raises(ValueError, match="見つかりません"):
        gateway.slot_history("花子", "antigravity")
    with pytest.raises(ValueError, match="見つかりません"):
        gateway.select_slot("花子", "antigravity")


def test_relayed_turn_answers_quietly(app: ArgosApp, caplog: pytest.LogCaptureFixture) -> None:
    """非公開のスロットへの相談は、答えだけを返し、通知・状態枠・ログに出さない。"""
    caplog.set_level(logging.INFO)
    status = app._dashboard_state.snapshot()["status"]
    display = app._dashboard_state.snapshot()["display_activity"]

    events = list(app._terminal_gateway.relay_turn("ひみつの相談", "花子", "antigravity"))

    assert events[-1] == {"event": "done", "text": "ひみつの答え"}
    assert _notices(app) == []
    assert app._dashboard_state.snapshot()["status"] == status
    assert app._dashboard_state.snapshot()["display_activity"] == display
    assert "ひみつ" not in caplog.text


def test_relayed_turn_rejects_blank_text(app: ArgosApp) -> None:
    """空白だけの相談は渡さない。"""
    assert list(app._terminal_gateway.relay_turn(" ", "花子", "antigravity")) == [
        {"event": "error", "message": "テキストが空です"}
    ]


def test_relayed_turn_is_not_a_passphrase(app: ArgosApp, monkeypatch: pytest.MonkeyPatch) -> None:
    """ロック中の相談は、合言葉として照合せずに断る。"""
    monkeypatch.setattr(app._auth_coord, "is_locked", lambda: True)
    monkeypatch.setattr(app._auth_coord, "ensure_authenticated", lambda *_arguments: pytest.fail("照合した"))

    events = list(app._terminal_gateway.relay_turn("合言葉", "花子", "antigravity"))

    assert events == [{"event": "error", "message": "本人確認が必要です", "code": "locked"}]


def test_relayed_turn_waits_for_busy_slot(app: ArgosApp) -> None:
    """応答を作っている途中のスロットには渡さず、会話の履歴も増やさない。"""
    app._dashboard_state.set_slot_busy("花子", "antigravity", True)

    events = list(app._terminal_gateway.relay_turn("相談", "花子", "antigravity"))

    assert [event["code"] for event in events] == ["busy"]
    assert app._dashboard_state.slot_messages("花子", "antigravity") == []


def test_only_public_slot_notifies_response() -> None:
    """応答が終わった知らせは、非公開のスロットの分だけ出さない。"""
    state = DashboardState()
    state.hide_slots([("花子", "antigravity")])
    state.notify_response("花子", "antigravity", "応答完了", "本文")
    state.notify_response("作業", "codex", "応答完了", "本文")
    assert [item["title"] for item in state.snapshot()["notifications"]] == ["作業 応答完了"]


def test_relay_api_needs_slot() -> None:
    """relay は、スロットを指定した文字の相談だけを受ける。"""
    terminal = FakeTerminalHandler([{"event": "done", "text": "答え"}])
    server, base = _start_server(terminal)
    path = base + "/api/terminal/turn?input_mode=relay"
    try:
        with _request(path + "&name=a&provider=b", method="POST", body="相談".encode(), content_type="text/plain") as response:
            assert "答え" in response.read().decode()
        with pytest.raises(urllib.error.HTTPError, match="400"):
            _request(path, method="POST", body=b"x", content_type="text/plain")
    finally:
        server.stop()
    assert terminal.relay_request == ("相談", "a", "b")
