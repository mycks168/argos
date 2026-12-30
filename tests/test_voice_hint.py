"""音声の会話でエージェントへ伝える指示と、その渡し方のテスト。"""

import tomllib
from pathlib import Path

import pytest
import yaml

from argos.services.agent import voice_hint
from argos.services.agent.voice_hint import (
    ANTIGRAVITY_VOICE_AGENT,
    CODEX_VOICE_CONFIG,
    VOICE_SYSTEM_INSTRUCTION,
    antigravity_agent_definition,
    ensure_antigravity_voice_agent,
    hermes_prompt,
    without_option,
)


def test_codex_config_is_toml_string_of_instruction():
    """Codex の -c に渡す値は、指示をそのまま表す TOML の文字列になる。"""
    key, value = CODEX_VOICE_CONFIG.split("=", 1)
    assert key == "developer_instructions"
    assert tomllib.loads(f"value = {value}")["value"] == VOICE_SYSTEM_INSTRUCTION


def test_without_option_detects_flag_and_value_forms():
    """追加の引数に同じオプションがあれば、ARGOS からは付けない。"""
    assert without_option(("--model", "x"), "--agent")
    assert not without_option(("--agent", "mine"), "--agent")
    assert not without_option(["--agent=mine"], "--agent")


def test_antigravity_agent_is_written_once(isolated_agent_definitions: Path):
    """agy のエージェントを書き出し、中身が同じなら書き直さない。"""
    path = isolated_agent_definitions / ".gemini" / "config" / "agents" / ANTIGRAVITY_VOICE_AGENT / "agent.md"
    assert ensure_antigravity_voice_agent() == ANTIGRAVITY_VOICE_AGENT
    assert path.read_text(encoding="utf-8") == antigravity_agent_definition()
    assert VOICE_SYSTEM_INSTRUCTION in antigravity_agent_definition()
    written_at = path.stat().st_mtime_ns
    ensure_antigravity_voice_agent()
    assert path.stat().st_mtime_ns == written_at
    path.write_text("古い定義", encoding="utf-8")
    ensure_antigravity_voice_agent()
    assert path.read_text(encoding="utf-8") == antigravity_agent_definition()


def test_antigravity_agent_write_failure_names_path(isolated_agent_definitions: Path):
    """書き出せないときは、書き出し先の場所を含めて知らせる。"""
    isolated_agent_definitions.mkdir(parents=True)
    (isolated_agent_definitions / ".gemini").write_text("ファイル", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"\.gemini/config/agents/argos-voice/agent\.md"):
        ensure_antigravity_voice_agent()


def test_user_home_is_home_directory(monkeypatch: pytest.MonkeyPatch):
    """agy の設定は、利用者のホームの下から探す。"""
    monkeypatch.undo()
    assert voice_hint.user_home() == Path.home()


def test_hermes_prompt_appends_instruction():
    """Hermes には、依頼の末尾に指示を付ける。"""
    assert hermes_prompt("質問") == f"質問\n\n（音声会話の補足：{VOICE_SYSTEM_INSTRUCTION}）"


def test_antigravity_agent_can_run_skills():
    """agy の定義に、スキルの実行と編集に要るツールを書く。省くと agy が使えるツールを絞るため。"""
    front_matter = antigravity_agent_definition().split("---\n")[1]
    tools = yaml.safe_load(front_matter)["tools"]
    assert {"run_command", "read_file", "edit_file", "write_file"} <= set(tools)
