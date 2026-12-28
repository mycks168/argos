"""高速振り分け（候補の絞り込みと ollama への2つの質問）と argos-tool コマンドのテスト。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import requests

from argos.config.ollama_endpoint import OllamaEndpoint
from argos.router.embedding_client import EmbeddingError
from argos.router.fast_router import FastRouter
from argos.router.registry import ToolRegistry
from argos.router.route_questions import select_question
from argos.tools import argos_tool
from argos.yaml_config import project_config_path

TOOLS = """
tools:
  - name: map_zoom
    description: 地図を拡大または縮小する
    safety: display
    params:
      direction: {type: enum, choices: [in, out]}
    command: ["{python}", "-c", "print('{direction}')"]
    reply: {by: direction, in: 拡大したよ。, out: 広域にしたよ。}
  - name: map_navigate
    description: ナビを開始する
    safety: confirm
    params:
      destination: {type: string, max_length: 10}
    command: ["{python}", "-c", "import sys; sys.exit(1)"]
    reply: "{destination}へナビするね。"
"""


class FakeResponse:
    """requests.Response の偽物。"""

    def __init__(self, data, status=200):
        """返すJSONと状態コードを保持する。"""
        self._data = data
        self.status_code = status

    def raise_for_status(self):
        """失敗の状態コードなら例外にする。"""
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        """JSONを返す。値が例外なら送出する。"""
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


def _registry(tmp_path) -> ToolRegistry:
    """テスト用のツール置き場を作る。"""
    folder = tmp_path / "tools"
    folder.mkdir()
    path = folder / "router.yaml"
    path.write_text(TOOLS, encoding="utf-8")
    path.chmod(0o644)
    return ToolRegistry((tmp_path,))


class FakeIndex:
    """ToolIndex の偽物。決めた名前を候補として返す。"""

    def __init__(self, names=("map_zoom", "map_navigate"), error=None):
        """返す候補か、送出する例外を保持する。"""
        self.names = list(names)
        self.error = error
        self.asked = []

    def search(self, text, tools, timeout_seconds):
        """候補を返す。"""
        self.asked.append((text, set(tools), timeout_seconds))
        if self.error is not None:
            raise self.error
        return self.names


class FakeOllama:
    """/api/chat の偽物。決めた応答を順に返し、送られた内容を残す。"""

    def __init__(self, *responses):
        """返す応答か例外を順に受け取る。"""
        self.responses = list(responses)
        self.sent = []

    def __call__(self, url, *, json, timeout):
        """送られた内容を残し、次の応答を返す。"""
        self.sent.append((url, json, timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, FakeResponse) else FakeResponse(response)


def _answer(**fields):
    """ollama が返す答えの JSON の形を作る。"""
    return {"message": {"content": json.dumps(fields)}}


ZOOM_IN = _answer(tool="map_zoom", args={"direction": "in"})
REQUESTED = _answer(kind="request_now")


def _router(tmp_path, *responses, index=None, timeout_seconds=0.8):
    """決めた応答を返す ollama につないだ振り分け器を作る。"""
    ollama = FakeOllama(*responses)
    endpoint = OllamaEndpoint("http://ollama-host:11434/", "gemma4:e4b", timeout_seconds=timeout_seconds)
    return FastRouter(_registry(tmp_path), endpoint, index or FakeIndex(), post=ollama), ollama


def test_decide_selects_tool_then_confirms_request(tmp_path):
    """候補から1つ選ばせたあと、そのツールだけを見せて今頼まれているかを確かめる。"""
    index = FakeIndex(["map_zoom"])
    router, ollama = _router(tmp_path, ZOOM_IN, REQUESTED, index=index, timeout_seconds=5)
    decision = router.decide(" 地図拡大して ")

    assert (decision.tool, decision.args, decision.reason) == ("map_zoom", {"direction": "in"}, "tool")
    assert decision.elapsed_ms >= 0
    text, names, timeout = index.asked[0]
    assert (text, names) == ("地図拡大して", {"map_zoom", "map_navigate"}) and 0 < timeout <= 5
    (url, select, first_timeout), (_, confirm, second_timeout) = ollama.sent
    assert url == "http://ollama-host:11434/api/chat"
    assert 0 < second_timeout <= first_timeout <= 5  # 待ち時間の上限は、質問ごとではなく全体にかかる
    assert select["model"] == "gemma4:e4b" and select["think"] is False and select["stream"] is False
    assert select["options"] == {"temperature": 0, "num_predict": 96} and select["keep_alive"] == "30m"
    assert select["messages"][1] == {"role": "user", "content": "地図拡大して"}
    assert "- map_zoom: 地図を拡大または縮小する | 引数: direction(必須:in/out)" in select["messages"][0]["content"]
    assert select["format"]["properties"]["tool"]["enum"] == ["none", "map_zoom"]  # 候補に残らないツールは見せない
    assert select["format"]["required"] == ["tool", "args"]
    assert "機能: 地図を拡大または縮小する" in confirm["messages"][0]["content"]
    assert '{"direction": "in"}' in confirm["messages"][0]["content"]
    assert confirm["format"]["properties"]["kind"]["enum"][0] == "request_now"
    assert router.spec("map_navigate").safety == "confirm"


@pytest.mark.parametrize("relation", ["negated", "report_or_opinion", "about_feature", "multiple", "unclear", "different"])
def test_decide_delegates_when_tool_is_not_requested_now(tmp_path, relation):
    """ツールは選べても、今頼まれていなければエージェントへ渡し、理由を残す。"""
    router, _ = _router(tmp_path, ZOOM_IN, _answer(kind=relation))
    decision = router.decide("地図を拡大しないで")
    assert (decision.tool, decision.args, decision.reason) == (None, {}, f"{relation}:map_zoom")


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (_answer(tool="none", args={}), "agent"),
        (_answer(tool="none", args={"direction": "in"}), "agent"),
        (_answer(tool="unknown", args={}), "unknown_tool"),
        (_answer(tool=["map_zoom"], args={}), "unknown_tool"),
        (_answer(tool="map_zoom", args="not json"), "bad_response"),
        (_answer(tool="map_zoom", args=["in"]), "bad_response"),
        (_answer(tool="map_zoom", args={"direction": "up"}), "invalid_args"),
        (_answer(tool="map_navigate", args={}), "invalid_args"),
        (_answer(tool="map_zoom", args={"direction": "in", "unexpected": "x"}), "invalid_args"),
        (_answer(tool="map_zoom"), "bad_response"),
        (_answer(tool="none", args={}, extra=True), "bad_response"),
        ({"message": {"content": ""}}, "bad_json"),
        ({"message": {"content": "[]"}}, "bad_response"),
        ({"message": {"content": {}}}, "bad_response"),
        ({"message": []}, "bad_response"),
        ({}, "bad_response"),
        ([], "bad_response"),
        (None, "bad_response"),
        (dict(ZOOM_IN, done_reason="length"), "truncated"),
        (dict(ZOOM_IN, done=False), "bad_response"),
        ({"message": {"content": "{}", "tool_calls": [{}]}}, "bad_response"),
        (requests.Timeout(), "timeout"),
        (requests.ConnectionError(), "error"),
        (FakeResponse({}, status=500), "error"),
        (FakeResponse(ValueError("bad json")), "error"),
    ],
)
def test_decide_falls_back_to_agent(tmp_path, response, reason):
    """ツールが決まらない・引数がおかしい・通信に失敗したときは、確かめる質問をせずにエージェントへ渡す。"""
    router, ollama = _router(tmp_path, response)
    decision = router.decide("何か")
    assert decision.tool is None and decision.reason.startswith(reason)
    assert len(ollama.sent) == 1


def test_decide_stops_when_total_time_is_used_up(tmp_path, monkeypatch):
    """絞り込みで時間を使い切ったら、LLM に聞かずにエージェントへ渡す。"""
    clock = iter([0.0, 0.1, 9.0, 9.0])
    monkeypatch.setattr("argos.router.fast_router.time.monotonic", lambda: next(clock))
    router, ollama = _router(tmp_path)
    assert router.decide("地図拡大して").reason == "timeout"
    assert ollama.sent == []


def test_decide_delegates_when_no_candidate_accepts_the_words(tmp_path):
    """検索で近くても、only_when に合うツールがなければ LLM に聞かずに渡す。索引には全部のツールを渡す。"""
    index = FakeIndex(names=("map_zoom",))
    router, ollama = _router(tmp_path, index=index)
    path = tmp_path / "tools" / "router.yaml"
    path.write_text(TOOLS.replace("  - name: map_zoom\n", "  - name: map_zoom\n    only_when: [地図]\n"), encoding="utf-8")
    assert router.decide("大きくして").reason == "no_candidates"
    assert ollama.sent == [] and "map_zoom" in index.asked[0][1]


def test_decide_delegates_when_candidates_are_unavailable(tmp_path):
    """索引がまだない・ベクトル化に失敗したときは、その理由を残してエージェントへ渡す。"""
    router, ollama = _router(tmp_path, index=FakeIndex(error=EmbeddingError("index_not_ready")))
    assert router.decide("地図拡大して").reason == "index_not_ready"
    assert ollama.sent == []


def test_catalog_describes_optional_and_parameterless_tools(tmp_path):
    """任意の引数と、引数のないツールも説明できる。"""
    registry = _registry(tmp_path)
    path = tmp_path / "extra.yaml"
    path.write_text('''tools:
  - name: timer_start
    description: タイマーを開始する
    params:
      minutes: {type: integer, required: false, description: 分}
    command: [unused]
    reply: 未実行
  - name: timer_list
    description: タイマーの残り時間を確認する
    command: [unused]
    reply: 未実行
''', encoding="utf-8")
    path.chmod(0o644)
    instruction = select_question(registry.tools()).instruction
    assert "minutes(任意:integer) 分" in instruction
    assert "- timer_list: タイマーの残り時間を確認する" in instruction.splitlines()


def test_decide_without_tools_or_text(tmp_path):
    """ツールが無い、発話が空なら問い合わせない。"""
    empty = FastRouter(ToolRegistry((tmp_path / "none",)), OllamaEndpoint("http://x", "m", timeout_seconds=0.8), FakeIndex(), post=FakeOllama())
    assert empty.decide("a").reason == "no_tools"
    router, ollama = _router(tmp_path)
    assert router.decide("  ").reason == "empty"
    assert ollama.sent == []


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path, monkeypatch):
    """argos-tool が手元の config.yaml を読んで、テストのプロセスの環境変数を変えないようにする。"""
    monkeypatch.setattr(os, "environ", {**os.environ, "ARGOS_CONFIG_FILE": str(tmp_path / "missing.yaml")})


def test_argos_tool_list_and_run(tmp_path, monkeypatch, capsys):
    """argos-tool で一覧を出し、同じ検証でツールを実行する。"""
    registry = _registry(tmp_path)
    (tmp_path / "broken.yaml").write_text("tools: [{name: x}]", encoding="utf-8")
    (tmp_path / "broken.yaml").chmod(0o644)
    monkeypatch.setattr(argos_tool, "ToolRegistry", lambda **_options: registry)

    assert argos_tool.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "- map_zoom(direction:in|out): 地図を拡大または縮小する" in out
    assert "- map_navigate(destination:string): ナビを開始する（実行前に利用者へ確認）" in out
    assert "! 読み飛ばし" in out

    assert argos_tool.main(["list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert {item["name"] for item in listed} == {"map_zoom", "map_navigate"}
    assert {item["safety"] for item in listed} == {"display", "confirm"}

    assert argos_tool.main(["run", "map_zoom", "--args", '{"direction": "in"}']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True and result["reply"] == "拡大したよ。"

    assert argos_tool.main(["run", "map_navigate", "--args", '{"destination": "博多"}']) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert argos_tool.main(["run", "map_zoom", "--args", '{"direction": "up"}']) == 2
    assert "どれか" in json.loads(capsys.readouterr().out)["error"]
    assert argos_tool.main(["run", "map_zoom", "--args", "[1]"]) == 2
    assert argos_tool.main(["run", "map_zoom", "--args", "{bad"]) == 2
    capsys.readouterr()


def test_argos_tool_list_empty(tmp_path, monkeypatch, capsys):
    """ツールが無ければ、そう出す。"""
    monkeypatch.setattr(argos_tool, "ToolRegistry", lambda **_options: ToolRegistry((tmp_path,)))
    assert argos_tool.main(["list"]) == 0
    assert "使えるツールはありません" in capsys.readouterr().out


def test_argos_tool_passes_config_yaml_to_tools(tmp_path, monkeypatch, capsys):
    """argos-tool は config.yaml の設定を環境変数にしてからツールを動かす。実プロセスの環境変数は上書きしない。"""
    config = tmp_path / "config.yaml"
    config.write_text("android:\n  url: http://100.64.0.10:8790\nlocation:\n  osrm_url: http://from-yaml\n", encoding="utf-8")
    monkeypatch.setattr(os, "environ", {"ARGOS_CONFIG_FILE": str(config), "OSRM_URL": "http://from-process"})
    monkeypatch.setattr(argos_tool, "ToolRegistry", lambda **_options: ToolRegistry((tmp_path / "none",)))

    assert argos_tool.main(["list"]) == 0
    capsys.readouterr()
    assert os.environ["ARGOS_ANDROID_URL"] == "http://100.64.0.10:8790"
    assert os.environ["OSRM_URL"] == "http://from-process"


def test_argos_tool_reports_broken_config_yaml(tmp_path, monkeypatch, capsys):
    """config.yaml が読めなければ、どのファイルかが分かる誤りとして返す。"""
    config = tmp_path / "config.yaml"
    config.write_text("- not a mapping\n", encoding="utf-8")
    monkeypatch.setattr(os, "environ", {"ARGOS_CONFIG_FILE": str(config)})

    assert argos_tool.main(["list"]) == 2
    assert str(config) in json.loads(capsys.readouterr().out)["error"]


def test_project_config_path_does_not_depend_on_working_directory(tmp_path, monkeypatch):
    """ARGOS_CONFIG_FILE がなければ、作業フォルダではなく ARGOS のフォルダの config.yaml を使う。"""
    monkeypatch.delenv("ARGOS_CONFIG_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    assert project_config_path() == Path(argos_tool.__file__).resolve().parents[3] / "config.yaml"


def test_argos_tool_applies_overrides_from_config_yaml(tmp_path, monkeypatch, capsys):
    """argos-tool は config.yaml の extensions.overrides で置き換えを許し、一覧に置き換えた定義を出す。"""
    config = tmp_path / "config.yaml"
    config.write_text("extensions:\n  overrides: [map_zoom]\n", encoding="utf-8")
    monkeypatch.setattr(os, "environ", {"ARGOS_CONFIG_FILE": str(config)})
    standard = tmp_path / "standard"
    standard.mkdir()
    _registry(standard)
    personal = tmp_path / "personal/mine/router.yaml"
    personal.parent.mkdir(parents=True)
    personal.write_text(
        "tools:\n  - name: map_zoom\n    description: 自分の拡大\n"
        "    command: [\"{python}\", \"-c\", \"print(1)\"]\n    reply: 拡大したよ。\n",
        encoding="utf-8",
    )
    personal.chmod(0o644)
    monkeypatch.setattr(
        argos_tool, "ToolRegistry", lambda **options: ToolRegistry((standard, tmp_path / "personal"), **options)
    )

    assert argos_tool.main(["list"]) == 0
    assert f"- map_zoom(): 自分の拡大（{personal} で置き換え）" in capsys.readouterr().out
