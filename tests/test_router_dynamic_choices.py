"""ツールの選択肢を設定・コマンドから取り出す仕組み（choices_from）と、候補の条件（only_when）のテスト。"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_router_registry import _write

from argos.router import dynamic_choices
from argos.router.dynamic_choices import DynamicChoices
from argos.router.registry import ToolRegistry
from argos.router.tool_index import _tool_texts
from argos.router.tool_parsing import load_file
from argos.router.tool_spec import ToolError

CONFIG = {"agent": {"slots": [{"name": "Codex"}, {"name": " Claude "}, {"name": "Codex"}, {"provider": "x"}, "文字", {"name": "長" * 41}]}}


def _tool(choices_from: str) -> str:
    """選択肢を取り出す引数を1つ持つツールの定義を作る。"""
    return (
        "tools:\n  - name: pick\n    description: 選ぶ\n    safety: display\n"
        f"    params: {{name: {{type: enum, choices_from: {choices_from}}}, note: {{required: false}}}}\n"
        "    command: ['{python}', -c, 'print(1)', '{name}']\n    reply: '{name}にしたよ。'\n"
    )


def _command_registry(tmp_path: Path, *, runs_in_background: bool = False) -> tuple[ToolRegistry, DynamicChoices, Path]:
    """names.txt の中身を選択肢にするツールの置き場を作る。"""
    source = tmp_path / "tools/names.txt"
    script = "print(open('names.txt').read())"
    _write(tmp_path, "tools/router.yaml", _tool(f"{{command: ['{{python}}', -c, \"{script}\"], refresh_seconds: 10}}"))
    choices = DynamicChoices(dict, runs_in_background=runs_in_background)
    return ToolRegistry((tmp_path,), choices=choices), choices, source


def _choices(registry: ToolRegistry) -> tuple[str, ...]:
    """今の選択肢を返す。"""
    return registry.get("pick").params[0].choices


def test_choices_come_from_config_and_are_validated(tmp_path):
    """設定の値を重ならないように選択肢へ入れ、一覧にない名前は実行前に弾く。設定は1回だけ読む。"""
    _write(tmp_path, "tools/router.yaml", _tool("{config: 'agent.slots[].name'}"))
    reads = []
    registry = ToolRegistry((tmp_path,), choices=DynamicChoices(lambda: reads.append(1) or CONFIG))

    assert _choices(registry) == ("Codex", "Claude")
    assert registry.tools()["pick"].has_all_choices
    assert registry.run("pick", {"name": "Codex"}).reply == "Codexにしたよ。"
    with pytest.raises(ToolError, match="どれか"):
        registry.run("pick", {"name": "Gemini"})
    assert reads == [1]


def test_missing_or_broken_config_gives_no_choices(tmp_path, caplog):
    """設定に項目がない・読めないときは選択肢を空にし、高速振り分けの候補にしない。"""
    _write(tmp_path, "tools/router.yaml", _tool("{config: 'agent.slots[].name'}"))

    def broken():
        """読めない設定。"""
        raise ValueError("書き間違い")

    for read_config in (dict, lambda: {"agent": {"slots": "文字"}}, broken):
        registry = ToolRegistry((tmp_path,), choices=DynamicChoices(read_config))
        assert not registry.tools()["pick"].has_all_choices
    assert "書き間違い" in caplog.text


def test_command_choices_are_refreshed_and_kept_on_failure(tmp_path, monkeypatch, caplog):
    """コマンドの出力は期限まで使い回し、取り直しに失敗したら前の値を残す。"""
    now = [100.0]
    monkeypatch.setattr(dynamic_choices.time, "monotonic", lambda: now[0])
    registry, _, source = _command_registry(tmp_path)
    assert _choices(registry) == ()
    assert "選択肢のコマンドに失敗" in caplog.text

    source.write_text("一\n二\n", encoding="utf-8")
    assert _choices(registry) == ()
    now[0] += dynamic_choices.RETRY_SECONDS
    assert _choices(registry) == ("一", "二")

    source.unlink()
    assert _choices(registry) == ("一", "二")
    now[0] += 10
    assert _choices(registry) == ("一", "二")


def test_background_command_does_not_block(tmp_path):
    """本体では裏で動かし、終わるまでは空、終わったら取り出した値を返す。"""
    registry, choices, source = _command_registry(tmp_path, runs_in_background=True)
    source.write_text("一\n", encoding="utf-8")
    assert _choices(registry) == ()
    choices.wait(10)
    assert _choices(registry) == ("一",)


def test_choices_become_search_texts(tmp_path):
    """取り出した選択肢も検索の文に入れる。"""
    _write(tmp_path, "tools/router.yaml", _tool("{config: 'agent.slots[].name'}"))
    registry = ToolRegistry((tmp_path,), choices=DynamicChoices(lambda: CONFIG))
    assert _tool_texts(registry.tools())["pick"] == ("選ぶ", "選ぶ：Codex", "選ぶ：Claude")


@pytest.mark.parametrize(
    ("choices_from", "message"),
    [
        ("1", "config か command"),
        ("{config: a, command: [a]}", "config か command"),
        ("{config: 'a b'}", "の形"),
        ("{config: 1}", "の形"),
        ("{config: dashboard.token}", "秘密"),
        ("{command: []}", "空です"),
        ("{command: ['{name}']}", "知らない置き換え"),
        ("{command: [a], refresh_seconds: 1}", "10以上"),
        ("{command: [a], refresh_seconds: true}", "10以上"),
        ("{config: a}, choices: [b]", "choices を書かない enum"),
    ],
)
def test_invalid_choices_from(tmp_path, choices_from, message):
    """書き間違いと、秘密の設定の取り出しは断る。"""
    with pytest.raises(ToolError, match=message):
        load_file(_write(tmp_path, "tools/router.yaml", _tool(choices_from)))


def test_only_when_limits_candidates(tmp_path):
    """only_when は、すべての条件に合う発話だけを候補にする。書かなければ条件なし。"""
    body = "tools: [{name: a, description: x, command: [a], reply: x, only_when: ['スロット|agent', '次|前']}]"
    spec = load_file(_write(tmp_path, "tools/router.yaml", body))[0]
    assert spec.for_utterance("次のスロット") and spec.for_utterance("次のAgent")
    assert spec.for_utterance("次に進めて") is None
    with pytest.raises(ToolError, match="正規表現"):
        load_file(_write(tmp_path, "tools/router.yaml", body.replace("次|前", "(次")))


SPOKEN_TOOL = (
    "tools: [{name: a, description: x, command: [a], reply: x, "
    "params: {who: {type: enum, choices: [花子, 'A.B'], spoken_as: '{choice}に'}}}]"
)


def test_spoken_as_offers_only_choices_in_the_utterance(tmp_path):
    """spoken_as を書いた引数は、発話に出てきた選択肢だけを選ばせる。1つもなければ候補にしない。"""
    spec = load_file(_write(tmp_path, "tools/router.yaml", SPOKEN_TOOL))[0]
    narrowed = spec.for_utterance("花子にご飯だよって伝えて")
    assert narrowed is not None and narrowed.params[0].choices == ("花子",)
    assert spec.params[0].choices == ("花子", "A.B")  # エージェントが使う定義は変えない
    assert spec.for_utterance("花粉にご飯だよって伝えて") is None
    assert spec.for_utterance("AxBに伝えて") is None  # 選択肢の記号は、正規表現として扱わない


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("'{choice}に'", "'に'", "が必要です"), ("'{choice}に'", "1", "が必要です"), ("'{choice}に'", "'({choice}'", "正規表現"),
        ("type: enum,", "type: enum, required: false,", "必須の enum"),
        ("type: enum, choices: [花子, 'A.B']", "type: string", "必須の enum"),
    ],
)
def test_invalid_spoken_as(tmp_path, before, after, message):
    """spoken_as の書き間違いは断る。"""
    with pytest.raises(ToolError, match=message):
        load_file(_write(tmp_path, "tools/router.yaml", SPOKEN_TOOL.replace(before, after)))


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("太郎にご飯だよって伝えて", ("太郎",)), ("お母さんに遅れるって送って", ("お母さん",)),
        ("太郎くんにお母さんが呼んでるって伝えて", ("太郎",)), ("ご飯だよって家族に通知して", ("家族",)),
        ("次郎にご飯だよって伝えて", ()), ("慎太郎にご飯だよって伝えて", ()), ("太郎が帰るって次郎に伝えて", ()),
    ],
)
def test_bundled_chat_tool_offers_only_spoken_destinations(text, names):
    """同梱のチャット送信は、「〜に」と言われた宛先だけを選ばせる。登録のない名前なら候補にしない。"""
    spec = load_file(Path(__file__).parents[1] / "skills/chat-message/router.yaml")[0]
    destination = dataclasses.replace(spec.params[0], choices=("家族", "太郎", "お母さん"))
    narrowed = dataclasses.replace(spec, params=(destination, *spec.params[1:])).for_utterance(text)
    assert (narrowed.params[0].choices if narrowed else ()) == names


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("次のスロットにして", "slot_move"), ("前のスロットに戻して", "slot_move"), ("スロット切り替えて", "slot_move"),
        ("Codexに切り替えて", "slot_select"), ("クロードに代わってくれる？", "slot_select"), ("Codex常駐にして。", "slot_select"),
        ("うん、進めて。", None), ("次に進めて", None), ("今のスロットどれ？", None), ("前の回答に戻って", None),
        ("常駐のほうにして", None), ("Codexにこのバグを直してもらって", None), ("クロードに切り替えて天気を聞いて", None),
        ("Codexに切り替えないで", None),
    ],
)
def test_bundled_slot_tools_accept_only_switching_words(text, name):
    """同梱のスロット切り替えは、切り替えを頼む言い方だけを候補にする。"""
    specs = {spec.name: spec for spec in load_file(Path(__file__).parents[1] / "skills/argos-slot/router.yaml")}
    accepted = {spec.name for spec in specs.values() if spec.for_utterance(text)}
    assert name in accepted if name else not accepted


def test_private_items_are_not_choices(tmp_path):
    """非公開の要素は、選択肢に出さない。"""
    _write(tmp_path, "tools/router.yaml", _tool("{config: 'agent.slots[].name'}"))
    slots = [{"name": "家"}, {"name": "花子", "is_private": True}]
    registry = ToolRegistry((tmp_path,), choices=DynamicChoices(lambda: {"agent": {"slots": slots}}))
    assert _choices(registry) == ("家",)
