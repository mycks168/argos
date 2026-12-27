"""常駐プロセスと保存済みスロットの対応を検証する。"""

import json
import subprocess
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from argos.services.agent.tmux.claude_session import (
    ClaudeTmuxSession,
    ClaudeTmuxSpec,
    ClaudeTmuxState,
    run_tmux,
    write_private_json,
)
from argos.services.agent.voice_hint import VOICE_SYSTEM_INSTRUCTION


def test_create_reuse_and_config_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """別クライアントから同じ保存情報へ再接続する。"""
    command = Mock(return_value="%27")
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    spec = ClaudeTmuxSpec("試験", str(tmp_path), ("claude",))
    session = ClaudeTmuxSession(tmp_path, spec)
    state, is_created = session.open()
    assert is_created
    assert command.call_args.args[0][-1].startswith("ユーザーへの")
    # 画面に出る依頼の文に付けない音声の補足は、起動時のシステム指示で1回だけ渡す。
    assert command.call_args.args[0][-1].endswith(VOICE_SYSTEM_INSTRUCTION)
    assert "--disallowedTools=AskUserQuestion" in command.call_args.args[0]
    assert (tmp_path / "session.json").stat().st_mode & 0o777 == 0o600
    assert "StopFailure" in json.loads((tmp_path / "hooks.json").read_text())["hooks"]
    command.return_value = f"{state.session_name}:0"
    assert ClaudeTmuxSession(tmp_path, spec).open() == (state, False)
    assert session.transport(state)._pane_target == "%27"
    changed = ClaudeTmuxSession(tmp_path, replace(spec, command=("claude", "--model", "sonnet")))
    with pytest.raises(RuntimeError, match="設定が変わって"):
        changed.open()
    command.return_value = "別セッション:0"
    with pytest.raises(RuntimeError, match="終了または変更"):
        session.verify(state)


def test_codex_launch_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """設定されたCODEX_HOMEを当該セッションだけへ引き継ぐ。"""
    command = Mock(return_value="%27")
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    spec = ClaudeTmuxSpec("試験", str(tmp_path), ("codex",), "codex", (("CODEX_HOME", str(tmp_path)),))
    session = ClaudeTmuxSession(tmp_path, spec)
    session.open()
    assert f"CODEX_HOME={tmp_path}" in command.call_args.args[0]
    assert spec.fingerprint != replace(spec, environment=()).fingerprint


def test_agy_launch_environment(tmp_path: Path) -> None:
    """最初の接続確認だけを起動時に送り、識別値は当該セッションへ限定する。"""
    hook_directory = tmp_path / ".agents"
    hook_directory.mkdir()
    (hook_directory / "hooks.json").write_text('{"argos-tmux":{}}')
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("agy",), "antigravity"))
    command, environment = session._launch_arguments("generation")
    assert "--prompt-interactive" in command
    assert "ARGOS_TMUX_GENERATION=generation" in environment


@pytest.mark.parametrize("failure", [OSError("secret"), subprocess.TimeoutExpired("tmux", 5)])
def test_process_error(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    """外部呼び出しの例外を日本語の文脈へ変換する。"""
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=failure))
    with pytest.raises(RuntimeError, match="operation=display-message"):
        run_tmux(["display-message"])


def test_process_exit_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """終了コードが失敗の場合はstdoutを成功値として返さない。"""
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 1, "secret")))
    with pytest.raises(RuntimeError, match="操作に失敗"):
        run_tmux(["display-message"])
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, " %27\n")))
    assert run_tmux(["display-message"]) == "%27"


def test_private_replacement(tmp_path: Path) -> None:
    """台帳の置換後に中間ファイルを残さない。"""
    path = tmp_path / "state.json"
    state = ClaudeTmuxState("session", "name", "%27", "hash")
    write_private_json(path, json.dumps(asdict(state)))
    assert json.loads(path.read_text())["pane_id"] == "%27"
    assert not path.with_suffix(".tmp").exists()


@pytest.mark.parametrize("content", ["[]", '{"pane_id":3}', "{}", "not-json"])
def test_corrupt_state(tmp_path: Path, content: str) -> None:
    """破損した台帳を無視して別のClaudeを起動しない。"""
    (tmp_path / "session.json").write_text(content)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    with pytest.raises(RuntimeError, match="台帳を読み込めません"):
        session.open()


def test_wrong_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """対応を書き換えられた場合は別セッションへアクセスしない。"""
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", Mock(return_value="%27"))
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    state, _is_created = session.open()
    path = tmp_path / "session.json"
    write_private_json(path, json.dumps(asdict(replace(state, session_name="別の作業"))))
    with pytest.raises(RuntimeError, match="台帳を読み込めません"):
        session.saved_state()


@pytest.mark.parametrize("has_journal", [True, False])
def test_reset_owned_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_journal: bool) -> None:
    """リセットで他のセッションを消さず、過去の回答記録を残す。"""
    command = Mock(return_value="%27")
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    session.reset()
    command.assert_not_called()
    state, _is_created = session.open()
    command.return_value = f"{state.session_name}:0"
    (tmp_path / "pending.json").write_text("{}")
    if has_journal:
        session.journal_path.write_text("以前の回答")
    session.reset()
    assert command.call_args.args[0] == ["kill-session", "-t", f"={state.session_name}"]
    assert session.saved_state() is None
    assert not (tmp_path / "pending.json").exists()
    if has_journal:
        assert (tmp_path / f"events.{state.session_id}.jsonl").read_text() == "以前の回答"


def _fake_tmux(alive: set[str]) -> Mock:
    """has-session は alive に含まれる名前だけ成功し、new-session は pane ID を返す偽 tmux。"""
    def run(arguments: list[str]) -> str:
        if arguments[0] == "has-session":
            if arguments[2].removeprefix("=") not in alive:
                raise RuntimeError("tmux操作に失敗しました: operation=has-session")
            return ""
        if arguments[0] == "new-session":
            alive.add(arguments[arguments.index("-s") + 1])
            return "%5"
        if arguments[0] == "kill-session":
            alive.discard(arguments[2].removeprefix("="))
            return ""
        return ""
    return Mock(side_effect=run)


def _write_transcript(tmp_path: Path, session_id: str) -> None:
    """偽の Claude 会話記録を作る。"""
    project = tmp_path / "claude" / "projects" / "-work"
    project.mkdir(parents=True, exist_ok=True)
    (project / f"{session_id}.jsonl").write_text("{}")


def test_claude_resumes_vanished_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """tmux ごと消えていたら、前の会話を引き継いだ新しい世代で起動し、未確定ターンを消す。"""
    alive: set[str] = set()
    command = _fake_tmux(alive)
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    first, _ = session.open()
    _write_transcript(tmp_path, first.session_id)
    alive.clear()
    (tmp_path / "pending.json").write_text("{}")
    (tmp_path / "manual.json").write_text("{}")
    second, is_created = session.open()
    assert is_created and second.session_id != first.session_id
    launch = command.call_args.args[0]
    resume_at = launch.index("--resume")
    assert launch[resume_at:resume_at + 3] == ["--resume", first.session_id, "--fork-session"]
    assert launch[launch.index("--session-id") + 1] == second.session_id
    assert not (tmp_path / "pending.json").exists() and not (tmp_path / "manual.json").exists()


@pytest.mark.parametrize("provider,flag", [("codex", "resume"), ("antigravity", "--conversation")])
def test_native_resume_uses_saved_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, flag: str,
) -> None:
    """Codex・agy は前の世代の native 会話IDで再開する。"""
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "hooks.json").write_text('{"argos-tmux":{}}')
    alive: set[str] = set()
    command = _fake_tmux(alive)
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("cli",), provider))
    first, _ = session.open()
    (tmp_path / "native.json").write_text(json.dumps({"generation": first.session_id, "native_id": "abc-123"}))
    alive.clear()
    session.open()
    launch = command.call_args.args[0]
    assert launch[launch.index(flag) + 1] == "abc-123"


@pytest.mark.parametrize("native", ["", "壊れた", '{"generation": "other", "native_id": "abc"}', '{"generation": "G", "native_id": "a b"}', "[]"])
def test_native_resume_falls_back_to_new_conversation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native: str) -> None:
    """会話IDが分からない・別世代・不正なら、新しい会話で起動する。"""
    alive: set[str] = set()
    command = _fake_tmux(alive)
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("codex",), "codex"))
    first, _ = session.open()
    if native:
        (tmp_path / "native.json").write_text(native.replace('"G"', json.dumps(first.session_id)))
    alive.clear()
    session.open()
    assert "resume" not in command.call_args.args[0]


def test_reset_after_session_vanished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """tmux が消えていてもリセットでき、kill-session は呼ばない。"""
    alive: set[str] = set()
    command = _fake_tmux(alive)
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    session.open()
    alive.clear()
    session.reset()
    assert session.saved_state() is None
    assert all(call.args[0][0] != "kill-session" for call in command.call_args_list)


def test_claude_falls_back_when_generation_left_no_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """再開した世代が発話前に消えたら、その世代が再開した会話へ戻る。どちらも無ければ新しい会話。"""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    alive: set[str] = set()
    command = _fake_tmux(alive)
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", command)
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    first, _ = session.open()
    _write_transcript(tmp_path, first.session_id)
    alive.clear()
    second, _ = session.open()
    assert second.resume_from == first.session_id
    alive.clear()
    third, _ = session.open()
    launch = command.call_args.args[0]
    assert launch[launch.index("--resume") + 1] == first.session_id
    assert third.resume_from == first.session_id
    (tmp_path / "claude" / "projects" / "-work" / f"{first.session_id}.jsonl").unlink()
    alive.clear()
    fourth, _ = session.open()
    assert "--resume" not in command.call_args.args[0]
    assert fourth.resume_from == ""


def test_old_state_without_resume_from_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """resume_from の無い以前の台帳も読み込める。"""
    monkeypatch.setattr("argos.services.agent.tmux.claude_session.run_tmux", _fake_tmux(set()))
    session = ClaudeTmuxSession(tmp_path, ClaudeTmuxSpec("試験", str(tmp_path), ("claude",)))
    state, _ = session.open()
    legacy = asdict(state)
    legacy.pop("resume_from")
    (tmp_path / "session.json").write_text(json.dumps(legacy))
    assert session.saved_state() == replace(state, resume_from="")
