"""スロット切り替えスクリプトのテスト。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest
import switch_slot

SLOTS = [{"name": "Codex", "provider": "codex"}, {"name": "Claude", "provider": "claude"}, {"name": "同名", "provider": "codex"},
         {"name": "同名", "provider": "claude"}]


class FakeArgos:
    """スロット API の偽物。要求を残し、選ばれたスロットを今のスロットにする。"""

    def __init__(self) -> None:
        """Codex を選んだ状態で始める。"""
        self.current = SLOTS[0]
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        """要求を残し、切り替えたあとの一覧を返す。"""
        assert timeout == switch_slot.REQUEST_TIMEOUT_SECONDS
        self.requests.append(request)
        if request.data is not None:
            assert isinstance(request.data, bytes)
            self.current = json.loads(request.data) or SLOTS[1]
        return io.BytesIO(json.dumps({"slots": SLOTS, "current": self.current}).encode())


@pytest.fixture
def argos(monkeypatch: pytest.MonkeyPatch) -> FakeArgos:
    """偽物の ARGOS につなぐ。"""
    fake = FakeArgos()
    monkeypatch.setattr(switch_slot, "project_environment", lambda: {"ARGOS_DASHBOARD_TOKEN": "秘密".encode().hex()})
    monkeypatch.setattr(switch_slot.urllib.request, "urlopen", fake)
    return fake


def test_select_by_name_keeps_unread(argos: FakeArgos, capsys: pytest.CaptureFixture[str]) -> None:
    """名前から provider を引き、未読を残して切り替える。"""
    assert switch_slot.main(["--name=Claude"]) == 0
    assert capsys.readouterr().out == "Claudeに切り替えたよ。\n"
    listing, select = argos.requests
    assert listing.full_url == "http://127.0.0.1:8765/api/terminal/slots" and listing.get_method() == "GET"
    assert select.full_url.endswith("/select?unread=keep")
    assert isinstance(select.data, bytes) and json.loads(select.data) == {"name": "Claude", "provider": "claude"}
    assert str(select.get_header("Authorization")).startswith("Bearer ")


def test_current_slot_is_not_selected_again(argos: FakeArgos, capsys: pytest.CaptureFixture[str]) -> None:
    """もう選んでいるスロットなら、切り替えずにそう答える。"""
    assert switch_slot.main(["--name=Codex"]) == 0
    assert capsys.readouterr().out == "もうCodexになってるよ。\n" and len(argos.requests) == 1


@pytest.mark.parametrize(("name", "count"), [("Gemini", 0), ("同名", 2)])
def test_undecidable_name_fails(argos: FakeArgos, capsys: pytest.CaptureFixture[str], name: str, count: int) -> None:
    """1つに決まらない名前では切り替えない。"""
    assert switch_slot.main([f"--name={name}"]) == 1
    assert f"{count}個" in capsys.readouterr().err and len(argos.requests) == 1


def test_move_without_token(argos: FakeArgos, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """向きで切り替える。トークンがなければ認証ヘッダーを付けない。"""
    monkeypatch.setattr(switch_slot, "project_environment", lambda: {"ARGOS_DASHBOARD_HOST": "argos", "ARGOS_DASHBOARD_PORT": "9000"})
    assert switch_slot.main(["--direction=next"]) == 0
    assert capsys.readouterr().out == "Claudeに切り替えたよ。\n"
    assert argos.requests[0].full_url == "http://argos:9000/api/terminal/slots/next?unread=keep"
    assert argos.requests[0].get_header("Authorization") is None


@pytest.mark.parametrize(
    ("failure", "message"),
    [(urllib.error.HTTPError("http://argos", 401, "", Message(), None), "HTTP 401"),
     (urllib.error.URLError("届かない"), "届かない"), (TimeoutError("遅い"), "遅い")],
)
def test_api_failure_is_reported(
    argos: FakeArgos, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception, message: str
) -> None:
    """API に届かない・断られたときは、理由を出して失敗にする。"""

    def fail(*_args: object, **_options: object) -> None:
        """決めた例外を投げる。"""
        raise failure

    monkeypatch.setattr(switch_slot.urllib.request, "urlopen", fail)
    assert switch_slot.main(["--name=Claude"]) == 1
    assert message in capsys.readouterr().err
