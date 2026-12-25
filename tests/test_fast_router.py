"""高速振り分け（ollama の JSON 分類）と argos-tool コマンドのテスト。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import requests

from argos.router.fast_router import ROUTER_SYSTEM_PROMPT, FastRouter, OllamaEndpoint
from argos.router.registry import ToolRegistry
from argos.tools import argos_tool
from argos.yaml_config import project_config_path

TOOLS = """
tools:
  - name: map_zoom
    description: 地図を拡大または縮小する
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


def _call(name, arguments):
    """ollama が返す分類 JSON の形を作る。"""
    return {"message": {"content": json.dumps({"kind": "direct_command", "tool": name, "args": arguments})}}


def test_decide_tool_and_request_body(tmp_path):
    """問い合わせ一回の JSON 分類でツールと引数を選び、tools は渡さない。"""
    sent = {}
    calls = []

    def post(url, json=None, timeout=None):
        """送った内容を記録して、ツール呼び出しを返す。"""
        sent.update(url=url, body=json, timeout=timeout)
        calls.append(url)
        return FakeResponse(_call("map_zoom", {"direction": "in"}))

    router = FastRouter(_registry(tmp_path), OllamaEndpoint("http://ollama-host:11434/", "gemma4:e4b", timeout_seconds=0.5), post=post)
    decision = router.decide("地図拡大して")
    assert (decision.tool, decision.args, decision.reason) == ("map_zoom", {"direction": "in"}, "tool")
    assert decision.elapsed_ms >= 0
    assert sent["url"] == "http://ollama-host:11434/api/chat"
    assert sent["timeout"] == 0.5
    body = sent["body"]
    assert body["model"] == "gemma4:e4b" and body["think"] is False and body["stream"] is False
    assert body["options"] == {"temperature": 0, "num_predict": 96}
    assert body["keep_alive"] == "30m" and len(calls) == 1
    assert body["messages"][0]["content"].startswith(ROUTER_SYSTEM_PROMPT)
    assert "- map_zoom: 地図を拡大または縮小する | 引数: direction(必須:in/out)" in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": "地図拡大して"}
    assert "tools" not in body
    assert body["format"]["properties"]["tool"]["enum"] == ["none", "map_zoom", "map_navigate"]
    assert body["format"]["properties"]["kind"]["enum"] == ["agent", "direct_command"]
    assert set(body["format"]["required"]) == {"kind", "tool", "args"}
    assert router.spec("map_navigate").safety == "confirm"


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        ({"message": {"content": ""}}, "bad_json"),
        (_call("unknown", {}), "unknown_tool"),
        (_call("map_zoom", "not json"), "bad_response"),
        (_call("map_zoom", {"direction": "up"}), "invalid_args"),
        (_call("map_navigate", {}), "invalid_args"),
        (_call("map_zoom", ["in"]), "bad_response"),
        (_call("map_zoom", {"direction": "in", "unexpected": "x"}), "invalid_args"),
        (_call("none", {}), "agent"),
        (_call("none", {"direction": "in"}), "bad_response"),
        (_call(["map_zoom"], {}), "unknown_tool"),
        (None, "bad_response"),
        ([], "bad_response"),
        ({}, "bad_response"),
        ({"message": []}, "bad_response"),
        ({"message": {"content": {}}}, "bad_response"),
        ({"message": {"content": "[]"}}, "bad_response"),
        ({"message": {"content": "null"}}, "bad_response"),
        ({"message": {"content": "{}"}}, "bad_response"),
        ({"message": {"content": '{"kind":"maybe","tool":"none","args":{}}'}}, "bad_response"),
        ({"message": {"content": '{"kind":"agent","tool":"map_zoom","args":{}}'}}, "bad_response"),
        ({"message": {"content": '{"kind":"agent","tool":"none","args":null}'}}, "bad_response"),
        ({"message": {"content": '{"kind":"agent","tool":"none","args":{},"extra":true}'}}, "bad_response"),
        (dict(_call("map_zoom", {"direction": "in"}), done_reason="length"), "truncated"),
        (dict(_call("map_zoom", {"direction": "in"}), done=False), "bad_response"),
        ({"message": {"tool_calls": [{"function": {"name": "map_zoom", "arguments": {"direction": "in"}}}]}}, "bad_response"),
    ],
)
def test_decide_falls_back_to_agent(tmp_path, response, reason):
    """ツールが決まらない・知らない・引数がおかしいときは、エージェントへ渡す。"""
    router = FastRouter(_registry(tmp_path), OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=lambda *a, **k: FakeResponse(response))
    decision = router.decide("何か")
    assert decision.tool is None
    assert decision.reason.startswith(reason)


def test_decide_rejects_json_string_arguments(tmp_path):
    """args はオブジェクトだけ受け付け、二重エンコードされた文字列は委譲する。"""
    router = FastRouter(_registry(tmp_path), OllamaEndpoint("http://x", "m", timeout_seconds=0.8),
                        post=lambda *a, **k: FakeResponse(_call("map_zoom", json.dumps({"direction": "out"}))))
    assert router.decide("広域にして").reason == "bad_response"


def test_decide_delegates_without_executing_or_retrying(tmp_path, monkeypatch):
    """委譲の応答を受けたら再推論もツール実行もせず、呼び出し側に返す。"""
    registry = _registry(tmp_path)
    calls = []

    def post(*args, **kwargs):
        """モデルによる委譲応答を返す。"""
        calls.append(kwargs)
        return FakeResponse({"message": {"content": '{"kind":"agent","tool":"none","args":{}}'}})

    def run(*args, **kwargs):
        """分類器からの実行を禁止する。"""
        raise AssertionError("分類器はツールを実行してはいけません")

    monkeypatch.setattr(registry, "run", run)
    router = FastRouter(registry, OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=post)
    assert router.decide("状況の説明").reason == "agent"
    assert len(calls) == 1


def test_catalog_updates_with_optional_and_parameterless_tools(tmp_path):
    """定義追加を次の問い合わせへ反映し、任意引数と引数なしも説明できる。"""
    registry = _registry(tmp_path)
    requests_sent = []

    def post(*args, **kwargs):
        """問い合わせを保存し、分類は委譲する。"""
        requests_sent.append(kwargs["json"])
        return FakeResponse({"message": {"content": '{"kind":"agent","tool":"none","args":{}}'}})

    router = FastRouter(registry, OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=post)
    router.decide("最初の発話")
    path = tmp_path / "extra.yaml"
    path.write_text('''tools:
  - name: timer_start
    description: タイマーを開始する
    params:
      minutes: {type: integer, required: false, description: 分}
      label: {type: string, required: false, description: 名前}
    command: [unused]
    reply: 未実行
  - name: timer_list
    description: タイマーの残り時間を確認する
    command: [unused]
    reply: 未実行
''', encoding="utf-8")
    path.chmod(0o644)
    router.decide("次の発話")
    first, second = requests_sent
    assert "timer_start" not in first["format"]["properties"]["tool"]["enum"]
    assert "timer_start" in second["format"]["properties"]["tool"]["enum"]
    catalog = second["messages"][0]["content"]
    assert "minutes(任意:integer) 分" in catalog and "label(任意:string) 名前" in catalog
    assert "- timer_list: タイマーの残り時間を確認する" in catalog.splitlines()


@pytest.mark.parametrize(
    ("post", "reason"),
    [
        (lambda *a, **k: (_ for _ in ()).throw(requests.Timeout()), "timeout"),
        (lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()), "error"),
        (lambda *a, **k: FakeResponse({}, status=500), "error"),
        (lambda *a, **k: FakeResponse(ValueError("bad json")), "error"),
    ],
)
def test_decide_survives_network_errors(tmp_path, post, reason):
    """時間切れ・接続失敗・壊れた応答は、例外にせずエージェントへ渡す。"""
    router = FastRouter(_registry(tmp_path), OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=post)
    assert router.decide("地図拡大して").reason == reason


def test_decide_without_tools_or_text(tmp_path):
    """ツールが無い、発話が空なら問い合わせない。"""
    def post(*args, **kwargs):
        """呼ばれたら失敗にする。"""
        raise AssertionError("問い合わせてはいけない")

    assert FastRouter(ToolRegistry((tmp_path,)), OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=post).decide("a").reason == "no_tools"
    assert FastRouter(_registry(tmp_path), OllamaEndpoint("http://x", "m", timeout_seconds=0.8), post=post).decide("  ").reason == "empty"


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
