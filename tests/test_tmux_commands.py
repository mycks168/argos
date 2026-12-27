"""常駐起動引数とworkspaceフックの隔離条件を確認する。"""

import json
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from argos.config.agent_slot import AgentSlot
from argos.config.loading import load_settings
from argos.services.agent.tmux.claude_client import ClaudeTmuxClient
from argos.services.agent.tmux.commands import (
    agy_environment,
    codex_hooks,
    interactive_command,
)
from argos.services.agent.voice_hint import ANTIGRAVITY_VOICE_AGENT, CODEX_VOICE_CONFIG


def test_codex_command(tmp_path: Path) -> None:
    """非対話・再開引数を拒否し、サブスクリプションの対話CLIを使う。"""
    settings = replace(load_settings(), codex_model="test-model", codex_extra_args=(), codex_bypass_sandbox=False)
    slot = AgentSlot("試験", "codex", str(tmp_path))
    command = interactive_command(settings, slot)
    assert "--no-daemon" in command and "never" in command and "test-model" in command
    assert "--dangerously-bypass-approvals-and-sandbox" in interactive_command(replace(settings, codex_bypass_sandbox=True), slot)
    client = ClaudeTmuxClient(replace(settings, codex_home=str(tmp_path), agent_state_path=str(tmp_path / "state")), slot)
    assert client._session._spec.environment == (("CODEX_HOME", str(tmp_path)),)
    for argument in ["exec", "--print", "--conversation=other"]:
        with pytest.raises(ValueError):
            interactive_command(settings, replace(slot, extra_args=(argument,)))
    with pytest.raises(ValueError):
        interactive_command(settings, replace(slot, provider="hermes"))


def test_agy_command(tmp_path: Path) -> None:
    """agyの権限・sandboxと設定済みモデルを引き継ぐ。"""
    settings = replace(load_settings(), antigravity_model="", antigravity_extra_args=(), antigravity_skip_permissions=True, antigravity_sandbox=True)
    command = interactive_command(settings, AgentSlot("試験", "antigravity", str(tmp_path)))
    assert "--dangerously-skip-permissions" in command and "--sandbox" in command


def test_codex_inline_hooks(tmp_path: Path) -> None:
    """JSONではなく有効なTOMLとしてCLIへ渡す。"""
    arguments = codex_hooks(tmp_path, "generation")
    for index in range(0, len(arguments), 2):
        assert arguments[index] == "--config"
        assert "hooks" in tomllib.loads(arguments[index + 1])


@pytest.mark.parametrize("provider", ["claude", "codex", "antigravity"])
def test_update_check_is_disabled_only_for_codex_startup(tmp_path: Path, provider: str) -> None:
    """常駐Codex以外の起動や設定指紋を変えず、更新案内を抑止する。"""
    settings = replace(load_settings(), agent_state_path=str(tmp_path / "state"))
    slot = AgentSlot("試験", provider, str(tmp_path), execution_mode="tmux")
    client = ClaudeTmuxClient(settings, slot)
    hooks = tmp_path / ".agents"
    hooks.mkdir()
    (hooks / "hooks.json").write_text(json.dumps({"argos-tmux": {}}))
    command, _environment = client._session._launch_arguments("generation")
    override = "check_for_update_on_startup=false"
    assert (override in command) is (provider == "codex")
    assert override not in client._session._spec.command
    if provider == "codex":
        assert command[command.index(override) - 1] == "--config"
        assert command.count(override) == 1
    # 音声で話す指示は、Codex は設定で、Antigravity はエージェントで、Claude はシステム指示で起動時に渡す。
    voice_arguments = {
        "codex": ["--config", CODEX_VOICE_CONFIG],
        "antigravity": ["--agent", ANTIGRAVITY_VOICE_AGENT],
        "claude": ["--append-system-prompt"],
    }[provider]
    position = command.index(voice_arguments[0], command.index(voice_arguments[0]) + 1) if provider == "codex" else command.index(voice_arguments[0])
    assert list(command[position:position + len(voice_arguments)]) == voice_arguments


def test_agy_environment(tmp_path: Path) -> None:
    """未導入のworkspaceを勝手に変更せず、明示的な設定を要求する。"""
    with pytest.raises(ValueError, match="workspace"):
        agy_environment(tmp_path, "generation", str(tmp_path))
    hooks = tmp_path / ".agents"
    hooks.mkdir()
    (hooks / "hooks.json").write_text(json.dumps({"argos-tmux": {}}))
    values = agy_environment(tmp_path, "generation", str(tmp_path))
    assert f"ARGOS_TMUX_HOOK_DIRECTORY={tmp_path}" in values
