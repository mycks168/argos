import json

import requests

from argos.services.wakeword.addressing import (
    ADDRESSING_RESPONSE_SCHEMA,
    MIN_TIMEOUT_SECONDS,
    OllamaAddressingJudge,
)

TIMEOUT_SECONDS = 1.5


class FakeResponse:
    """requests.Response の代わり。"""

    def __init__(self, data: object, *, status_error: Exception | None = None) -> None:
        self._data = data
        self._status_error = status_error

    def raise_for_status(self) -> None:
        if self._status_error is not None:
            raise self._status_error

    def json(self) -> object:
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


def _content(value: object) -> dict[str, object]:
    """Ollama の応答の形にする。"""
    return {"message": {"content": json.dumps(value)}, "done": True}


def _judge(response=None, error: Exception | None = None, timeout_seconds: float = TIMEOUT_SECONDS):
    """送った内容を記録する偽の送信で判定器を作る。"""
    sent = []

    def post(url, json, timeout):
        sent.append({"url": url, "json": json, "timeout": timeout})
        if error is not None:
            raise error
        return response

    judge = OllamaAddressingJudge(
        url="http://ollama:11434/", model="gemma4:e4b", timeout_seconds=timeout_seconds, post=post
    )
    return judge, sent


def test_judge_sends_structured_request_without_examples():
    """スキーマで答えを縛り、温度0・思考なし・読み込んだままで問い合わせる。"""
    judge, sent = _judge(FakeResponse(_content({"usage": "vocative"})))

    decision = judge.judge("  アルゴス、明日の天気は？ ")

    assert decision.is_addressed is True
    assert decision.reason == "judged"
    assert decision.elapsed_ms >= 0
    request = sent[0]
    assert request["url"] == "http://ollama:11434/api/chat"
    assert request["timeout"] == TIMEOUT_SECONDS
    body = request["json"]
    assert body["model"] == "gemma4:e4b"
    assert body["format"] == ADDRESSING_RESPONSE_SCHEMA
    assert body["think"] is False
    assert body["stream"] is False
    assert body["keep_alive"] == "30m"
    assert body["options"]["temperature"] == 0
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    assert body["messages"][1]["content"] == "アルゴス、明日の天気は？"


def test_judge_returns_false_when_not_addressed():
    """話題に出しただけと判定されたら False を返す。"""
    judge, _ = _judge(FakeResponse(_content({"usage": "topic"})))

    assert judge.judge("アルゴスってさぁ、全然反応しないよね").is_addressed is False


def test_judge_reports_timeout():
    """時間切れは判定できなかった結果にする。"""
    judge, _ = _judge(error=requests.Timeout("遅い"))

    decision = judge.judge("アルゴス")

    assert decision.is_addressed is None
    assert decision.reason == "timeout"


def test_judge_reports_connection_and_http_errors(caplog):
    """接続の失敗とHTTPエラーは、接続先を含めて記録し、判定できなかった結果にする。"""
    judge, _ = _judge(error=requests.ConnectionError("つながらない"))
    assert judge.judge("アルゴス").reason == "error"
    assert "http://ollama:11434/api/chat" in caplog.text

    judge, _ = _judge(FakeResponse({}, status_error=requests.HTTPError("500")))
    assert judge.judge("アルゴス").reason == "error"

    judge, _ = _judge(FakeResponse(ValueError("JSONではない")))
    assert judge.judge("アルゴス").reason == "error"


def test_judge_rejects_unexpected_response_shapes():
    """応答の形が違えば、判定できなかった結果にする。"""
    shapes = [
        [],
        {"message": "文字列"},
        {"message": {"content": 1}},
        {"message": {"content": "JSONではない"}},
        _content(["配列"]),
        _content({"usage": "both"}),
    ]
    for shape in shapes:
        judge, _ = _judge(FakeResponse(shape))
        decision = judge.judge("アルゴス")
        assert decision.is_addressed is None
        assert decision.reason == "bad_response"


def test_judge_keeps_minimum_timeout():
    """待つ上限が0以下でも、最低限の時間は待つ。"""
    judge, sent = _judge(FakeResponse(_content({"usage": "vocative"})), timeout_seconds=0)

    judge.judge("アルゴス")

    assert sent[0]["timeout"] == MIN_TIMEOUT_SECONDS
