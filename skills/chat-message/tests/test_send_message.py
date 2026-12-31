"""チャットへの送信スクリプトのテスト。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest
import send_message


class FakeBridge:
    """チャットブリッジの偽物。要求を残し、決めた応答か失敗を返す。"""

    def __init__(self) -> None:
        """宛先が2つある状態で始める。"""
        self.answer: object = {"destinations": ["家族", "花子"]}
        self.failure: Exception | None = None
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        """要求を残して答える。"""
        assert timeout == send_message.REQUEST_TIMEOUT_SECONDS
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return io.BytesIO(json.dumps(self.answer).encode())


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeBridge:
    """設定を用意し、偽物のブリッジにつなぐ。"""
    (tmp_path / "config.yaml").write_text("api_port: 9000\n", encoding="utf-8")
    (tmp_path / "secrets.env").write_text("OTHER=1\nCHAT_BRIDGE_API_TOKEN=api-token\n", encoding="utf-8")
    fake = FakeBridge()
    monkeypatch.setattr(send_message, "CONFIG_DIRECTORY", tmp_path)
    monkeypatch.setattr(send_message.urllib.request, "urlopen", fake)
    return fake


def _refusal(status: int, body: bytes) -> urllib.error.HTTPError:
    """ブリッジが断ったときの失敗。"""
    return urllib.error.HTTPError("http://127.0.0.1", status, "", Message(), io.BytesIO(body))


def test_sends_and_repeats_what_was_sent(bridge: FakeBridge, capsys: pytest.CaptureFixture[str]) -> None:
    """宛先と本文を渡し、送った内容を返す。"""
    assert send_message.main(["--destination=家族", "--text=ご飯だよ"]) == 0
    assert capsys.readouterr().out == "家族に「ご飯だよ」と送ったよ。\n"
    request = bridge.requests[0]
    assert request.full_url == "http://127.0.0.1:9000/v1/messages"
    assert request.get_header("Authorization") == "Bearer api-token"
    assert isinstance(request.data, bytes)
    assert json.loads(request.data) == {"destination": "家族", "text": "ご飯だよ"}


def test_answers_with_registered_name(bridge: FakeBridge, capsys: pytest.CaptureFixture[str]) -> None:
    """呼び方で頼まれても、登録した名前で答える。"""
    bridge.answer = {"destination": "花子", "message_id": "1"}
    assert send_message.main(["--destination=お母さん", "--text=ご飯だよ"]) == 0
    assert capsys.readouterr().out == "花子に「ご飯だよ」と送ったよ。\n"


def test_lists_destinations(bridge: FakeBridge, capsys: pytest.CaptureFixture[str]) -> None:
    """宛先を1行に1つ出す。"""
    assert send_message.main(["--list"]) == 0
    assert capsys.readouterr().out == "家族\n花子\n"


def test_list_is_empty_without_bridge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ブリッジを使わない環境では、宛先がないものとして成功する。"""
    monkeypatch.setattr(send_message, "CONFIG_DIRECTORY", tmp_path / "none")
    assert send_message.main(["--list"]) == 0
    assert capsys.readouterr().out == ""
    assert send_message.main(["--destination=家族", "--text=x"]) == 1


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (_refusal(504, b""), "届いたか分からない"),
        (TimeoutError(), "届いたか分からない"),
        (_refusal(502, '{"error": "権限がないよ"}'.encode()), "送れなかったよ。権限がないよ"),
        (_refusal(500, b"broken"), "HTTP 500"),
        (urllib.error.URLError("refused"), "つながらない"),
    ],
)
def test_explains_failure(bridge: FakeBridge, capsys: pytest.CaptureFixture[str], failure: Exception, message: str) -> None:
    """届いていないのか、届いたか分からないのかを分けて伝える。"""
    bridge.failure = failure
    assert send_message.main(["--destination=家族", "--text=x"]) == 1
    assert message in capsys.readouterr().err


def test_rejects_unexpected_answer(bridge: FakeBridge) -> None:
    """応答の形が違えば失敗にする。"""
    bridge.answer = []
    assert send_message.main(["--list"]) == 1
