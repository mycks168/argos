"""agy stream-json 常駐クライアントの試験。偽の agy スクリプトを実プロセスとして起動する。"""

from __future__ import annotations

import json
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

import pytest
from test_antigravity_cli import _settings

from argos.config.agent_slot import AgentSlot
from argos.services.agent.client import create_provider_client
from argos.services.agent.providers.antigravity import stream
from argos.services.agent.providers.antigravity.stream import (
    AgyStreamProcess,
    AntigravityStreamClient,
    _ProcessRegistry,
    _strip_io_args,
    parse_go_duration,
)

# 偽 agy: 引数を記録し、init と各ターンのイベントを stream-json で返す
FAKE_AGY = textwrap.dedent(
    """
    import json, sys, time
    args = sys.argv[1:]
    with open(sys.argv[0] + ".args", "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\\n")
    if "--input-format" not in args:
        sys.exit(2)
    cid = args[args.index("--conversation") + 1] if "--conversation" in args else "new-conv"
    def emit(obj):
        print(json.dumps(obj, ensure_ascii=False), flush=True)
    if "BAD_INIT" in args:
        emit({"event": "result", "result": {"status": "ERROR"}})
        sys.exit(1)
    emit({"event": "init", "conversation_id": cid, "init": {}})
    print("not json", flush=True)
    sys.stderr.write("stderr line\\n"); sys.stderr.flush()
    turns = 0
    for line in sys.stdin:
        content = json.loads(line)["message"]["content"]
        turns += 1
        if content == "EXIT":
            sys.exit(3)
        if content == "HANG":
            time.sleep(30)
        if content == "FAIL":
            emit({"event": "result", "result": {"status": "ERROR", "error": "boom"}})
            continue
        if content == "BROKEN":
            emit({"event": "result", "result": "x"})
            continue
        emit("noise")
        emit({"event": "step_update", "step_update": {"step_type": "user_input", "state": "DONE"}})
        emit({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "考え中"}})
        emit({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file"}})
        emit({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": f"{content}:{turns}"}})
        emit({"event": "result", "result": {"status": "SUCCESS", "response": "x"}})
    """
)


@pytest.fixture
def fake_agy(tmp_path: Path) -> Path:
    """実行可能な偽 agy を作り、パスを返す。"""
    script = tmp_path / "fake_agy.py"
    script.write_text(FAKE_AGY, encoding="utf-8")
    wrapper = tmp_path / "agy"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _client(tmp_path: Path, fake_agy: Path, registry: _ProcessRegistry, **slot_kwargs: object) -> AntigravityStreamClient:
    """偽 agy を使うクライアントを作る。"""
    work = tmp_path / "work"
    if work.exists():
        work.rmdir()
    settings = replace(
        _settings(tmp_path), antigravity_print_timeout="5s", antigravity_skip_permissions=True, antigravity_sandbox=False,
    )
    slot = AgentSlot(
        name="高速常駐", provider="antigravity", cwd=str(tmp_path / "work"),
        command=str(fake_agy), execution_mode="stream", **slot_kwargs,  # type: ignore[arg-type]
    )
    return AntigravityStreamClient(settings, slot, registry=registry)


def _recorded_args(fake_agy: Path) -> list[list[str]]:
    """偽 agy が記録した起動引数の一覧を返す。"""
    path = fake_agy.parent / "fake_agy.py.args"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_multi_turn_reuses_process_and_resumes(tmp_path: Path, fake_agy: Path) -> None:
    """1プロセスで複数ターンを処理し、再起動時は保存した会話IDで再開する。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry, model="m1")
    assert list(client.ask_stream("やあ")) == ["考え中", "やあ:1"]
    assert client.ask("次") == "考え中次:2"
    assert len(_recorded_args(fake_agy)) == 1
    first = _recorded_args(fake_agy)[0]
    assert first[:3] == ["--dangerously-skip-permissions", "--model", "m1"]
    assert first[-5:] == ["--input-format", "stream-json", "--output-format", "stream-json", "--print="]
    assert (client.current_name, client.current_provider, client.current_model) == ("高速常駐", "antigravity", "m1")
    assert client.next_slot() == "高速常駐"

    registry.stop_all()
    other = _client(tmp_path, fake_agy, registry, model="m1")
    assert other.ask("再開") == "考え中再開:1"
    assert _recorded_args(fake_agy)[1][3:5] == ["--conversation", "new-conv"]
    registry.stop_all()


def test_reset_clears_conversation(tmp_path: Path, fake_agy: Path) -> None:
    """リセットでプロセスを止め、次は会話IDなしで起動する。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry)
    client.ask("a")
    client.reset_current()
    assert registry.get(client._key) is None
    client.ask("b")
    assert "--conversation" not in _recorded_args(fake_agy)[-1]
    registry.stop_all()


def test_failed_result_raises_and_keeps_process(tmp_path: Path, fake_agy: Path) -> None:
    """失敗結果は例外にし、プロセスは次のターンで使い続ける。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry)
    with pytest.raises(RuntimeError, match="boom"):
        client.ask("FAIL")
    with pytest.raises(RuntimeError, match="解釈"):
        client.ask("BROKEN")
    assert client.ask("ok") == "考え中ok:3"
    registry.stop_all()


def test_process_exit_mid_turn_restarts(tmp_path: Path, fake_agy: Path) -> None:
    """ターン途中でプロセスが落ちたら例外にし、次は起動し直す。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry)
    with pytest.raises(RuntimeError, match="途中で終了"):
        client.ask("EXIT")
    assert client.ask("再試行") == "考え中再試行:1"
    assert len(_recorded_args(fake_agy)) == 2
    registry.stop_all()


def test_turn_timeout_discards_process(tmp_path: Path, fake_agy: Path) -> None:
    """時間切れでプロセスを捨てる。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry)
    client._turn_timeout = 0.5
    with pytest.raises(TimeoutError):
        client.ask("HANG")
    assert registry.get(client._key) is None


def test_abandoned_turn_discards_process(tmp_path: Path, fake_agy: Path) -> None:
    """途中で読むのをやめたターンの残りが次へ混ざらないよう、プロセスを捨てる。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry)
    generator = client.ask_stream("途中")
    assert next(generator) == "考え中"
    generator.close()
    assert registry.get(client._key) is None
    assert client.ask("新") == "考え中新:1"
    registry.stop_all()


def test_bad_init_raises(tmp_path: Path, fake_agy: Path) -> None:
    """init が来なければ起動失敗として例外にする。"""
    registry = _ProcessRegistry()
    client = _client(tmp_path, fake_agy, registry, extra_args=("BAD_INIT",))
    with pytest.raises(RuntimeError, match="起動に失敗"):
        client.ask("x")
    assert registry.get(client._key) is None


def test_send_to_dead_process_raises(tmp_path: Path, fake_agy: Path) -> None:
    """終了済みプロセスへの送信は例外にする。stop は二重に呼んでも安全。"""
    process = AgyStreamProcess([str(fake_agy), "--input-format"], str(tmp_path))
    process.wait_init()
    process.stop()
    process.stop()
    with pytest.raises(RuntimeError, match="終了"):
        process.send("x")


def test_wait_init_reports_eof(tmp_path: Path, fake_agy: Path) -> None:
    """起動直後に終了したらログイン等の確認を促す。"""
    process = AgyStreamProcess([str(fake_agy)], str(tmp_path))
    with pytest.raises(RuntimeError, match="プロセスが終了"):
        process.wait_init()


def test_next_event_timeout(tmp_path: Path, fake_agy: Path) -> None:
    """イベントが来なければ TimeoutError にする。"""
    process = AgyStreamProcess([str(fake_agy), "--input-format"], str(tmp_path))
    process.wait_init()
    with pytest.raises(TimeoutError):
        while True:
            process.next_event(0.3)
    process.stop()


@pytest.mark.parametrize(
    "value,expected",
    [("10m0s", 600.0), ("1h", 3600.0), ("1.5s", 1.5), ("500ms", 0.5), ("0s", 0.0), ("", 0.0)],
)
def test_parse_go_duration(value: str, expected: float) -> None:
    """Go 形式の時間を秒に変換する。"""
    assert parse_go_duration(value) == expected


def test_parse_go_duration_invalid() -> None:
    """解釈できない時間は例外にする。"""
    with pytest.raises(ValueError):
        parse_go_duration("10分")


def test_strip_io_args() -> None:
    """入出力系の引数を値ごと取り除き、ほかは残す。"""
    args = ("--output-format", "json", "--print=x", "-p", "y", "--project", "p", "--effort=low")
    assert _strip_io_args(args) == ["--project", "p", "--effort=low"]


def test_build_command_options(tmp_path: Path, fake_agy: Path) -> None:
    """サンドボックスや権限設定をコマンドへ反映する。"""
    client = _client(tmp_path, fake_agy, _ProcessRegistry())
    client._settings = replace(client._settings, antigravity_skip_permissions=False, antigravity_sandbox=True, antigravity_extra_args=())
    assert client.build_command("") == [
        str(fake_agy), "--sandbox", "--agent", "argos-voice", "--input-format", "stream-json", "--output-format", "stream-json", "--print=",
    ]
    # 利用者が追加の引数でエージェントを選んでいれば、ARGOS からは付けない。
    client._settings = replace(client._settings, antigravity_extra_args=("--agent", "mine"))
    assert client.build_command("")[2:4] == ["--agent", "mine"]


def test_rejects_other_provider(tmp_path: Path) -> None:
    """antigravity 以外のスロットは受け付けない。"""
    with pytest.raises(ValueError):
        AntigravityStreamClient(_settings(tmp_path), AgentSlot(name="x", provider="codex", cwd=str(tmp_path)))


def test_factory_creates_stream_client(tmp_path: Path) -> None:
    """execution_mode=stream のローカルスロットは常駐クライアントになる。"""
    settings = _settings(tmp_path)
    slot = AgentSlot(name="s", provider="antigravity", cwd=str(tmp_path), execution_mode="stream")
    assert isinstance(create_provider_client(settings, slot), AntigravityStreamClient)
    with pytest.raises(ValueError):
        create_provider_client(settings, replace(slot, slot_type="remote"))


def test_registry_drops_dead_process(tmp_path: Path, fake_agy: Path) -> None:
    """死んだプロセスはレジストリから自動で外れる。"""
    registry = _ProcessRegistry()
    process = AgyStreamProcess([str(fake_agy), "--input-format"], str(tmp_path))
    process.wait_init()
    registry.put("k", process)
    process.stop()
    assert registry.get("k") is None
    registry.discard("missing")


def test_append_log_ignores_errors(tmp_path: Path) -> None:
    """ログが書けなくても例外にしない。"""
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    stream._append_log(blocker / "sub" / "log", "x")
