"""ツール置き場（router.yaml）の読み込み・検証・実行のテスト。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from argos.router import registry as registry_module
from argos.router import tool_spec
from argos.router.registry import ToolRegistry, default_tool_dirs
from argos.router.tool_parsing import load_file
from argos.router.tool_spec import ToolError

GOOD = """
tools:
  - name: map_zoom
    description: 地図を拡大または縮小する
    params:
      direction: {type: enum, choices: [in, out]}
    command: ["{python}", "-c", "print('{direction}')"]
    reply: {by: direction, in: 拡大したよ。, out: 広域にしたよ。}
    examples: [地図拡大して]
  - name: say
    description: 言葉を返す
    params:
      word: {type: string, max_length: 5}
      count: {type: integer, minimum: 1, maximum: 3, required: false}
    command: ["{python}", "-c", "import sys; print(sys.argv[1:])", "{word}", "{count}"]
    undo: ["{python}", "-c", "print('undo')"]
    reply: "{word}って言ったよ。"
    env: {ROUTER_TEST: "1"}
    timeout_seconds: 5
"""


def _write(directory: Path, name: str, text: str, mode: int = 0o644) -> Path:
    """定義ファイルを書いて権限を整える。"""
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_load_and_run_tools(tmp_path):
    """定義を読み、引数を検証して実行し、値ごとの返事を返す。"""
    _write(tmp_path, "maps/router.yaml", GOOD)
    registry = ToolRegistry((tmp_path,))
    tools = registry.tools()
    assert set(tools) == {"map_zoom", "say"}
    assert registry.errors == {}

    result = registry.run("map_zoom", {"direction": "out"})
    assert result.ok and result.reply == "広域にしたよ。"
    assert result.stdout.strip() == "out"

    result = registry.run("say", {"word": "やあ"})
    assert result.ok and result.reply == "やあって言ったよ。"
    # 空の任意引数（count）はコマンドから省く。
    assert result.stdout.strip() == "['やあ']"
    assert registry.run("say", {"word": "やあ", "count": 2}).stdout.strip() == "['やあ', '2']"
    undo = registry.run("say", {"word": "やあ"}, undo=True)
    assert undo.ok and undo.reply == "" and undo.stdout.strip() == "undo"
    with pytest.raises(ToolError):
        registry.run("map_zoom", {"direction": "in"}, undo=True)


def test_tool_schema_for_llm(tmp_path):
    """LLM の tools API に渡す形にする。例は説明に添える。"""
    path = _write(tmp_path, "maps/router.yaml", GOOD)
    spec = {s.name: s for s in load_file(path)}["say"]
    schema = spec.tool_schema()["function"]
    assert schema["name"] == "say"
    assert schema["parameters"]["required"] == ["word"]
    assert schema["parameters"]["properties"]["count"] == {"type": "integer", "minimum": 1, "maximum": 3}
    zoom = {s.name: s for s in load_file(path)}["map_zoom"].tool_schema()["function"]
    assert "（例：地図拡大して）" in zoom["description"]
    assert zoom["parameters"]["properties"]["direction"]["enum"] == ["in", "out"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({}, "指定されていません"),
        ({"word": "あいうえおか"}, "5 文字以内"),
        ({"word": "a\nb"}, "制御文字"),
        ({"word": "  "}, "空でない"),
        ({"word": "a", "count": 9}, "1〜3"),
        ({"word": "a", "count": "x"}, "整数"),
        ({"word": "a", "count": True}, "整数"),
        ({"word": "a", "extra": 1}, "未対応の引数"),
    ],
)
def test_invalid_args_are_rejected(tmp_path, args, message):
    """引数の型・長さ・範囲・余計な引数をはじく。"""
    _write(tmp_path, "t/router.yaml", GOOD)
    with pytest.raises(ToolError, match=message):
        ToolRegistry((tmp_path,)).get("say").validate_args(args)


def test_enum_rejects_unknown_value(tmp_path):
    """enum は決めた値だけ受け付ける。"""
    _write(tmp_path, "t/router.yaml", GOOD)
    with pytest.raises(ToolError, match="どれか"):
        ToolRegistry((tmp_path,)).get("map_zoom").validate_args({"direction": "up"})


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("tools: 1", "tools:"),
        ("tools: [{name: Bad, description: x, command: [a], reply: x}]", "ツール名"),
        ("tools: [{name: a, command: [a], reply: x}]", "description"),
        ("tools: [{name: a, description: x, command: [a]}]", "reply"),
        ("tools: [{name: a, description: x, reply: x}]", "command"),
        ("tools: [{name: a, description: x, command: [a], reply: x, foo: 1}]", "未対応の項目"),
        ("tools: [{name: a, description: x, command: ['{nope}'], reply: x}]", "知らない置き換え"),
        ("tools: [{name: a, description: x, command: [a], reply: x, safety: maybe}]", "safety"),
        ("tools: [{name: a, description: x, command: [a], reply: x, timeout_seconds: 0}]", "timeout_seconds"),
        ("tools: [{name: a, description: x, command: [a], reply: x, env: {A: 1}}]", "env"),
        ("tools: [{name: a, description: x, command: [a], reply: x, cwd: 1}]", "cwd"),
        ("tools: [{name: a, description: x, command: [a], reply: x, examples: [a, b, c, d, e, f]}]", "examples"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: [1]}]", "params"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {python: {}}}]", "引数名"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {p: 1}}]", "テーブル"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {p: {type: list}}}]", "type"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {p: {type: enum}}}]", "choices"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {p: {max_length: 999}}}]", "max_length"),
        ("tools: [{name: a, description: x, command: [a], reply: x, params: {p: {type: integer, minimum: a}}}]", "整数"),
        ("tools: [{name: a, description: x, command: [a], reply: {by: p, x: y}, params: {p: {}}}]", "enum の引数名"),
        ("tools: [{name: a, description: x, command: [a], reply: {by: p, b: y}, params: {p: {type: enum, choices: [b, c]}}}]", "default"),
        ("tools: [{name: a, description: x, command: [a], reply: {by: p, b: 1, c: y}, params: {p: {type: enum, choices: [b, c]}}}]", "文字列"),
        ("tools: [1]", "テーブル"),
        ("tools: [{name: a, description: x, command: [1], reply: x}]", "文字列の配列"),
        (": : :", "読み込めません"),
    ],
)
def test_invalid_definitions(tmp_path, body, message):
    """書き間違いは、理由付きの ToolError にする。"""
    path = _write(tmp_path, "router.yaml", body)
    with pytest.raises(ToolError, match=message):
        load_file(path)


def test_tool_without_safety_is_left_to_agent(tmp_path):
    """safety を書いていないツールは、高速振り分けでは動かさない（足しただけで勝手に動かさない）。"""
    spec = load_file(_write(tmp_path, "router.yaml", "tools: [{name: a, description: x, command: [a], reply: x}]"))[0]
    assert spec.safety == "agent"


def test_reply_default_covers_other_values(tmp_path):
    """値ごとの返事に無い値は default を使う。"""
    body = ("tools: [{name: a, description: x, command: ['{python}', -c, pass], "
            "reply: {by: p, b: びー, default: そのほか}, params: {p: {type: enum, choices: [b, c]}}}]")
    spec = load_file(_write(tmp_path, "router.yaml", body))[0]
    assert spec.format_reply({"p": "b"}) == "びー"
    assert spec.format_reply({"p": "c"}) == "そのほか"


def test_broken_file_is_skipped_and_others_load(tmp_path, caplog):
    """1つのファイルが壊れていても、ほかのツールは使える。重複名は後のほうを捨てる。"""
    _write(tmp_path, "a/router.yaml", GOOD)
    _write(tmp_path, "b/router.yaml", "tools: [{name: bad}]")
    _write(tmp_path, "extra.yaml", "tools: [{name: say, description: x, command: [a], reply: x}]")
    registry = ToolRegistry((tmp_path, tmp_path / "missing"))
    assert set(registry.tools()) == {"map_zoom", "say"}
    assert any("b/router.yaml" in path for path in registry.errors)
    assert any("重複" in error for error in registry.errors.values())


def test_reloads_when_file_changes(tmp_path):
    """ファイルを書き換えると、再起動せずに次の呼び出しで読み直す。"""
    path = _write(tmp_path, "t/router.yaml", "tools: [{name: one, description: x, command: [a], reply: x}]")
    registry = ToolRegistry((tmp_path,))
    assert set(registry.tools()) == {"one"}
    assert set(registry.tools()) == {"one"}  # 変わっていなければ読み直さない
    path.write_text("tools: [{name: two, description: x, command: [a], reply: x}]", encoding="utf-8")
    future = time.time() + 5
    os.utime(path, (future, future))
    assert set(registry.tools()) == {"two"}
    with pytest.raises(ToolError, match="ありません"):
        registry.get("one")


def test_untrusted_files_are_not_loaded(tmp_path):
    """他人が書き換えられるファイルは、コマンドを実行する設定なので読まない。"""
    _write(tmp_path, "t/router.yaml", GOOD, mode=0o666)
    registry = ToolRegistry((tmp_path,))
    assert registry.tools() == {}
    assert "安全でない" in next(iter(registry.errors.values()))


def test_untrusted_owner_is_rejected(tmp_path, monkeypatch):
    """持ち主が自分でないファイルも読まない。"""
    path = _write(tmp_path, "t/router.yaml", GOOD)
    other = os.getuid() + 1
    monkeypatch.setattr(registry_module.os, "getuid", lambda: other)
    assert registry_module._trusted(path) is False
    assert registry_module._trusted(tmp_path / "nope.yaml") is False


def test_run_failure_timeout_and_missing_command(tmp_path):
    """失敗・時間切れ・起動できないコマンドは ok=False で返す（例外にしない）。"""
    body = """
tools:
  - {name: fail, description: x, command: ["{python}", -c, "import sys; sys.exit(3)"], reply: x}
  - {name: slow, description: x, command: ["{python}", -c, "import time; time.sleep(5)"], reply: x, timeout_seconds: 0.2}
  - {name: gone, description: x, command: [/nonexistent/command], reply: x}
  - {name: here, description: x, command: ["{python}", -c, "import os; print(os.getcwd())"], reply: x, cwd: "{argos_root}"}
"""
    _write(tmp_path, "t/router.yaml", body)
    registry = ToolRegistry((tmp_path,))
    failed = registry.run("fail")
    assert not failed.ok and failed.returncode == 3 and failed.reply == ""
    slow = registry.run("slow")
    assert not slow.ok and slow.returncode is None
    gone = registry.run("gone")
    assert not gone.ok and gone.stderr
    here = registry.run("here")
    assert here.ok and Path(here.stdout.strip()) == tool_spec.argos_root()


def test_build_argv_fills_fixed_placeholders(tmp_path):
    """{python}・{skill_dir}・{argos_root} を埋める。"""
    body = "tools: [{name: a, description: x, command: ['{python}', '{skill_dir}/s.py', '{argos_root}'], reply: x}]"
    spec = load_file(_write(tmp_path, "skill/router.yaml", body))[0]
    argv = spec.build_argv({})
    assert argv[0] == sys.executable
    assert argv[1] == str(tmp_path / "skill" / "s.py")
    assert argv[2] == str(tool_spec.argos_root())


def test_default_dirs_and_bundled_definitions():
    """既定の置き場は標準スキル・個人スキル・個人ツールの順。同梱の定義はそのまま読める。"""
    dirs = default_tool_dirs()
    assert dirs[0] == tool_spec.argos_root() / "skills"
    assert dirs[1] == Path("~/.config/argos/skills").expanduser()
    assert dirs[2] == Path("~/.config/argos/router-tools").expanduser()
    registry = ToolRegistry((dirs[0],))
    tools = registry.tools()
    assert {"screen_layout", "dashboard_clear", "rain_radar", "weather_forecast"} <= set(tools)
    assert registry.errors == {}
    assert {spec.safety for spec in tools.values()} == {"display"}  # 同梱のツールは、その場で実行してよいものだけ
    radar = tools["rain_radar"]
    assert radar.build_argv(radar.validate_args({}))[-1] == "center"  # 地名がなければ --query を渡さない
    assert radar.build_argv(radar.validate_args({"place": "テスト駅"}))[-1] == "--query=テスト駅"
    weather = tools["weather_forecast"]
    assert weather.safety == "display"  # 運転中に確認を挟まない
    assert weather.build_argv(weather.validate_args({}))[-1].endswith("show_weather_forecast.py")
    assert weather.build_argv(weather.validate_args({"place": "名古屋", "period": "tomorrow"}))[-2:] == ["--query=名古屋", "--period=tomorrow"]


def test_stdout_placeholder_only_in_reply(tmp_path):
    """{stdout} は返事の中だけで使え、コマンドの出力の最後の行に置き換わる。"""
    ok = "tools: [{name: a, description: x, command: ['{python}', -c, \"print('1行目'); print('結果だよ')\"], reply: '{stdout}'}]"
    _write(tmp_path, "t/router.yaml", ok)
    result = ToolRegistry((tmp_path,)).run("a")
    assert result.ok and result.reply == "結果だよ"
    bad = "tools: [{name: a, description: x, command: ['{stdout}'], reply: x}]"
    with pytest.raises(ToolError, match="知らない置き換え"):
        load_file(_write(tmp_path, "bad.yaml", bad))


PERSONAL_TOOL = """
tools:
  - name: {name}
    description: 個人で足したツール
    command: ["{{python}}", "-c", "print('personal')"]
    reply: "{{stdout}}"
"""


def test_personal_skill_tools_are_loaded_by_default(monkeypatch, tmp_path):
    """個人スキルのフォルダに置いた router.yaml も、既定の置き場として読む。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    _write(tmp_path, ".config/argos/skills/mine/router.yaml", PERSONAL_TOOL.format(name="my_tool"))

    registry = ToolRegistry()
    tools = registry.tools()

    assert tools["my_tool"].source == tmp_path / ".config/argos/skills/mine/router.yaml"
    assert "screen_layout" in tools  # 標準のツールも並んで使える
    assert registry.run("my_tool").reply == "personal"


def test_personal_tool_with_standard_name_does_not_replace_it(monkeypatch, tmp_path):
    """標準と同じ名前の個人ツールは使わず、重複の誤りとして記録する。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _write(tmp_path, ".config/argos/skills/mine/router.yaml", PERSONAL_TOOL.format(name="screen_layout"))

    registry = ToolRegistry()
    tools = registry.tools()

    assert tools["screen_layout"].source.is_relative_to(tool_spec.argos_root() / "skills")
    assert "screen_layout" in registry.errors[str(path)]


def _standard_and_personal(tmp_path: Path) -> tuple[Path, Path, Path]:
    """標準と個人の置き場に、同じ名前 my_tool のツールを置く。"""
    _write(tmp_path, "standard/maps/router.yaml", PERSONAL_TOOL.format(name="my_tool").replace("personal", "standard"))
    personal = _write(tmp_path, "personal/mine/router.yaml", PERSONAL_TOOL.format(name="my_tool"))
    return tmp_path / "standard", tmp_path / "personal", personal


def test_override_replaces_named_tool_with_later_definition(tmp_path):
    """extensions.overrides に書いた名前だけ、後から読んだ個人の定義で置き換え、置き換えたことを記録する。"""
    standard_dir, personal_dir, personal = _standard_and_personal(tmp_path)

    registry = ToolRegistry((standard_dir, personal_dir), overrides=("my_tool",))

    assert registry.tools()["my_tool"].source == personal
    assert registry.run("my_tool").reply == "personal"
    assert registry.replaced == {"my_tool": standard_dir / "maps/router.yaml"}
    assert registry.errors == {}


def test_without_override_duplicate_stays_error(tmp_path):
    """名前を書いていなければ、今までどおり標準を使い、個人側は重複の誤りにする。"""
    standard_dir, personal_dir, personal = _standard_and_personal(tmp_path)

    registry = ToolRegistry((standard_dir, personal_dir))

    assert registry.run("my_tool").reply == "standard"
    assert registry.replaced == {}
    assert "重複" in registry.errors[str(personal)]


def test_override_replaces_only_once(tmp_path):
    """置き換えは1回だけ。3つ目の同じ名前は重複の誤りにし、どれが使われるかを曖昧にしない。"""
    standard_dir, personal_dir, personal = _standard_and_personal(tmp_path)
    third = _write(tmp_path, "personal/extra.yaml", PERSONAL_TOOL.format(name="my_tool").replace("personal", "third"))

    registry = ToolRegistry((standard_dir, personal_dir), overrides=("my_tool",))

    assert registry.tools()["my_tool"].source == personal
    assert "重複" in registry.errors[str(third)]


def test_unused_overrides_are_reported_with_reason(tmp_path):
    """置き換える個人のツールがない名前と、どこにもない名前は、理由を添えて記録する。"""
    _write(tmp_path, "standard/maps/router.yaml", PERSONAL_TOOL.format(name="my_tool"))

    registry = ToolRegistry((tmp_path / "standard",), overrides=("my_tool", "no_such_tool"))

    assert "my_tool" in registry.tools()
    assert registry.errors == {
        "extensions.overrides の my_tool": "置き換える個人のツールがないため、標準のまま使います",
        "extensions.overrides の no_such_tool": "その名前のツールがありません",
    }


def test_stamp_skips_files_that_disappeared(tmp_path):
    """読み直しの判定では、消えたファイルを飛ばす。"""
    registry = ToolRegistry(dirs=(tmp_path,))
    assert registry._current_stamp([tmp_path / "missing.yaml"]) == ()


def test_param_schema_includes_description():
    """引数に説明があれば、LLM に渡す定義にも載せる。"""
    param = tool_spec.ToolParam(name="place", type="string", description="行き先")
    assert param.json_schema()["description"] == "行き先"
