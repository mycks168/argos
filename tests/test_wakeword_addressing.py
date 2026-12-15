import json

import requests

from argos.services.wakeword.addressing import (
    ADDRESSING_RESPONSE_SCHEMA,
    FOLLOWUP_RESPONSE_SCHEMA,
    MAX_PREVIOUS_REPLY_CHARS,
    MIN_TIMEOUT_SECONDS,
    ConversationTurn,
    OllamaAddressingJudge,
    last_conversation_turn,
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
    judge, sent = _judge(FakeResponse(_content({"listener": "argos"})))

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
    judge, _ = _judge(FakeResponse(_content({"listener": "person"})))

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
        _content({"listener": "both"}),
    ]
    for shape in shapes:
        judge, _ = _judge(FakeResponse(shape))
        decision = judge.judge("アルゴス")
        assert decision.is_addressed is None
        assert decision.reason == "bad_response"


def test_judge_keeps_minimum_timeout():
    """待つ上限が0以下でも、最低限の時間は待つ。"""
    judge, sent = _judge(FakeResponse(_content({"listener": "argos"})), timeout_seconds=0)

    judge.judge("アルゴス")

    assert sent[0]["timeout"] == MIN_TIMEOUT_SECONDS


def test_judge_followup_sends_previous_turn_as_history():
    """直前のやりとりを会話の履歴として渡し、長い応答は先頭だけにする。"""
    judge, sent = _judge(FakeResponse(_content({"continues": True})))
    long_reply = "晴れ" * MAX_PREVIOUS_REPLY_CHARS

    decision = judge.judge_followup(ConversationTurn(" 今日の天気は? ", long_reply), " 明日の天気は? ")

    assert decision.is_addressed is True
    body = sent[0]["json"]
    assert body["format"] == FOLLOWUP_RESPONSE_SCHEMA
    assert [message["role"] for message in body["messages"]] == ["system", "user", "assistant", "user"]
    assert body["messages"][1]["content"] == "今日の天気は?"
    assert body["messages"][2]["content"] == long_reply[:MAX_PREVIOUS_REPLY_CHARS]
    assert body["messages"][3]["content"] == "明日の天気は?"


def test_judge_followup_reads_continues_answer():
    """会話の続きでなければ False、答えの形が違えば判定できなかった結果にする。"""
    turn = ConversationTurn("今日の天気は?", "晴れだよ")
    judge, _ = _judge(FakeResponse(_content({"continues": False})))
    assert judge.judge_followup(turn, "ママ、ご飯まだ?").is_addressed is False

    judge, _ = _judge(FakeResponse(_content({"continues": "no"})))
    assert judge.judge_followup(turn, "ママ、ご飯まだ?").reason == "bad_response"


def test_last_conversation_turn_takes_latest_reply_and_its_request():
    """最後の応答と、その前の利用者の依頼を取り出す。空の文と、応答で終わらない履歴は使わない。"""
    messages = [
        {"role": "user", "text": "前の依頼"},
        {"role": "assistant", "text": "前の応答"},
        {"role": "user", "text": "今日の天気は?"},
        {"role": "assistant", "text": "晴れだよ"},
        {"role": "assistant", "text": ""},
    ]
    assert last_conversation_turn(messages) == ConversationTurn("今日の天気は?", "晴れだよ")
    assert last_conversation_turn([*messages, {"role": "user", "text": "途中"}]) is None
    assert last_conversation_turn([{"role": "assistant", "text": "起動したよ"}]) is None
    assert last_conversation_turn([]) is None


def test_judge_rejects_broadcast_listener():
    """放送の音声（listener=media）は、話しかけとして受け付けない。"""
    judge, _ = _judge(FakeResponse(_content({"listener": "media"})))

    assert judge.judge("アルゴスの新作が発表されました").is_addressed is False
