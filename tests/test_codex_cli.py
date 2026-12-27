import json
from pathlib import Path

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.services.agent.providers.codex.cli import CodexCliClient
from argos.services.agent.session_store import slot_key as session_slot_key
from argos.services.agent.voice_hint import CODEX_VOICE_CONFIG


def _settings(tmp_path, stream_mode="stream"):
    return Settings(
        agent_provider="codex",
        agent_state_path=str(tmp_path / "argos-state" / "agent-sessions.json"),
        stt_gateway_url="http://stt",
        stt_language="ja",
        stt_gateway_token="",
        tts_filter_url="",
        tts_filter_token="",
        tts_delimiters="。！？!?",
        voicevox_url="http://voicevox",
        voicevox_speaker=2,
        voicevox_sample_rate=48000,
        voicevox_speed_scale=1.0,
        audio_input_device="in",
        audio_output_device="out",
        audio_output_card="",
        audio_output_volume=90,
        audio_sample_rate=16000,
        lcd_enabled=False,
        lcd_width=76,
        lcd_height=284,
        lcd_x_offset=82,
        lcd_y_offset=18,
        lcd_dc_pin="D25",
        lcd_cs_pin="D5",
        lcd_reset_pin="D24",
        lcd_baudrate=4_000_000,
        lcd_font_path="",
        lcd_font_size=16,
        dashboard_enabled=False,
        dashboard_host="127.0.0.1",
        dashboard_port=8765,
        dashboard_token="",
        ptt_gpio=17,
        silence_rms_threshold=200,
        dry_run=True,
        agent_slots=(AgentSlot("作業", "codex", str(tmp_path)),),
        codex_home=str(tmp_path / "codex-home"),
        codex_model="gpt-5",
        codex_sandbox="workspace-write",
        codex_bypass_sandbox=False,
        codex_approval_policy="on-request",
        codex_extra_args=("--json",),
        antigravity_command="agy",
        antigravity_home="~/.gemini/antigravity-cli",
        antigravity_extra_args=(),
        codex_stream_mode=stream_mode,
    )


def test_ask_starts_and_resumes(monkeypatch, tmp_path):
    calls = []

    class FakeStdin:
        def __init__(self):
            self.value = ""

        def write(self, text):
            self.value += text

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return ""

    class FakeProc:
        def __init__(self, command, cwd, env):
            self.command = command
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.stdout = iter(
                [
                    json.dumps(
                        {
                            "type": "thread.started",
                            "thread_id": "019e71e4-27fb-74d1-82a2-9b0ab58f0846",
                        }
                    )
                    + "\n",
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {"type": "agent_message", "text": "応答です"},
                        }
                    )
                    + "\n"
                ]
            )
            self.cwd = cwd
            self.env = env

        def wait(self, timeout=None):
            output_file = self.command[self.command.index("-o") + 1]
            Path(output_file).write_text("応答です", encoding="utf-8")
            calls.append((self.command, self.stdin.value, self.cwd, self.env))
            return 0

    def fake_popen(command, stdin, stdout, stderr, text, cwd, env):
        return FakeProc(command, cwd, env)

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", fake_popen)
    client = CodexCliClient(_settings(tmp_path))

    assert client.ask("こんにちは") == "応答です"
    assert client.ask("続き") == "応答です"

    assert calls[0][0][:4] == ["codex", "exec", "-c", CODEX_VOICE_CONFIG]
    assert "resume" not in calls[0][0]
    assert calls[1][0][:5] == ["codex", "exec", "-c", CODEX_VOICE_CONFIG, "resume"]
    assert "--last" not in calls[1][0]
    assert "019e71e4-27fb-74d1-82a2-9b0ab58f0846" in calls[1][0]
    assert "-a" not in calls[0][0]
    assert "-C" in calls[0][0]
    assert "-s" in calls[0][0]
    assert "-C" not in calls[1][0]
    assert "-s" not in calls[1][0]
    assert calls[0][1] == "こんにちは"
    assert calls[0][2] == str(tmp_path)
    assert calls[0][3]["CODEX_HOME"] == str(tmp_path / "codex-home")


def test_ask_resumes_persisted_session_after_restart(monkeypatch, tmp_path):
    calls = []

    class FakeStdin:
        def __init__(self):
            self.value = ""

        def write(self, text):
            self.value += text

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return ""

    class FakeProc:
        def __init__(self, command, cwd, env):
            self.command = command
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.stdout = iter(
                [
                    json.dumps(
                        {
                            "type": "thread.started",
                            "thread_id": "019e71e4-27fb-74d1-82a2-9b0ab58f0846",
                        }
                    )
                    + "\n",
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {"type": "agent_message", "text": "応答です"},
                        }
                    )
                    + "\n",
                ]
            )
            self.cwd = cwd
            self.env = env

        def wait(self, timeout=None):
            output_file = self.command[self.command.index("-o") + 1]
            Path(output_file).write_text("応答です", encoding="utf-8")
            calls.append((self.command, self.stdin.value, self.cwd, self.env))
            return 0

    def fake_popen(command, stdin, stdout, stderr, text, cwd, env):
        return FakeProc(command, cwd, env)

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", fake_popen)
    settings = _settings(tmp_path)

    assert CodexCliClient(settings).ask("初回") == "応答です"
    assert CodexCliClient(settings).ask("再起動後") == "応答です"

    assert "resume" not in calls[0][0]
    assert calls[1][0][:5] == ["codex", "exec", "-c", CODEX_VOICE_CONFIG, "resume"]
    assert "019e71e4-27fb-74d1-82a2-9b0ab58f0846" in calls[1][0]
    assert calls[1][1] == "再起動後"


def test_ask_saves_session_id_from_session_file(monkeypatch, tmp_path):
    calls = []
    session_id = "019e7227-f7ad-74a3-98ee-fb8c5ac4c165"

    class FakeStdin:
        def __init__(self):
            self.value = ""

        def write(self, text):
            self.value += text

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return ""

    class FakeProc:
        def __init__(self, command, cwd, env):
            self.command = command
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.stdout = iter(
                [
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {"type": "agent_message", "text": "応答です"},
                        }
                    )
                    + "\n",
                ]
            )
            self.cwd = cwd
            self.env = env

        def wait(self, timeout=None):
            output_file = self.command[self.command.index("-o") + 1]
            Path(output_file).write_text("応答です", encoding="utf-8")
            session_file = (
                Path(self.env["CODEX_HOME"])
                / "sessions"
                / "2026"
                / "05"
                / "29"
                / f"rollout-2026-05-29T14-14-42-{session_id}.jsonl"
            )
            session_file.parent.mkdir(parents=True, exist_ok=True)
            session_file.write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {"id": session_id, "cwd": self.cwd, "originator": "codex_exec"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            calls.append((self.command, self.stdin.value, self.cwd, self.env))
            return 0

    def fake_popen(command, stdin, stdout, stderr, text, cwd, env):
        return FakeProc(command, cwd, env)

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", fake_popen)
    settings = _settings(tmp_path)

    assert CodexCliClient(settings).ask("初回") == "応答です"
    assert CodexCliClient(settings).ask("再起動後") == "応答です"

    assert "resume" not in calls[0][0]
    assert calls[1][0][:5] == ["codex", "exec", "-c", CODEX_VOICE_CONFIG, "resume"]
    assert session_id in calls[1][0]


def test_stream_mode_does_not_repeat_final_summary(monkeypatch, tmp_path):
    """streamモードでは、完了後のまとめが途中経過と異なっても二重に読み上げない。"""

    class FakeStdin:
        def write(self, text):
            pass

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return ""

    class FakeProc:
        def __init__(self, command):
            self.command = command
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.stdout = iter(
                [
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "こんにちは"}}) + "\n",
                ]
            )

        def wait(self, timeout=None):
            output_file = self.command[self.command.index("-o") + 1]
            # Codexの最終出力が途中経過の単純な続きではなく、まとめ直しになっているケース
            Path(output_file).write_text("まとめ: こんにちはと挨拶しました", encoding="utf-8")
            return 0

    def fake_popen(command, stdin, stdout, stderr, text, cwd, env):
        return FakeProc(command)

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", fake_popen)
    client = CodexCliClient(_settings(tmp_path, stream_mode="stream"))

    assert client.ask("やって") == "こんにちは"


def test_final_mode_skips_partial_and_yields_summary_once(monkeypatch, tmp_path):
    """finalモードでは途中経過を読み上げず、完了後のまとめだけを1回返す。"""

    class FakeStdin:
        def write(self, text):
            pass

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return ""

    class FakeProc:
        def __init__(self, command):
            self.command = command
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.stdout = iter(
                [
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "こんにちは"}}) + "\n",
                ]
            )

        def wait(self, timeout=None):
            output_file = self.command[self.command.index("-o") + 1]
            Path(output_file).write_text("まとめ: こんにちはと挨拶しました", encoding="utf-8")
            return 0

    def fake_popen(command, stdin, stdout, stderr, text, cwd, env):
        return FakeProc(command)

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", fake_popen)
    client = CodexCliClient(_settings(tmp_path, stream_mode="final"))

    assert client.ask("やって") == "まとめ: こんにちはと挨拶しました"


def test_ask_raises_on_codex_error(monkeypatch, tmp_path):
    class FakeStdin:
        def write(self, text):
            pass

        def close(self):
            pass

    class FakeStderr:
        def read(self):
            return "失敗"

    class FakeProc:
        stdin = FakeStdin()
        stdout = iter([])
        stderr = FakeStderr()

        def wait(self, timeout=None):
            return 2

    monkeypatch.setattr("argos.services.agent.providers.codex.cli.subprocess.Popen", lambda *args, **kwargs: FakeProc())
    client = CodexCliClient(_settings(tmp_path))

    try:
        client.ask("壊れる")
    except RuntimeError as exc:
        assert "codex-cli エラー" in str(exc)
    else:
        raise AssertionError("RuntimeError が発生しませんでした")


def test_slot_switch_and_reset(tmp_path):
    settings = _settings(tmp_path)
    settings = Settings(
        **{
            **settings.__dict__,
            "agent_slots": (
                AgentSlot("一番", "codex", str(tmp_path)),
                AgentSlot("二番", "codex", str(tmp_path)),
            ),
        }
    )
    client = CodexCliClient(settings)

    assert client.current_name == "一番"
    assert client.next_slot() == "二番"
    client.reset_current()


def test_bypass_sandbox_adds_codex_bypass_flag(tmp_path):
    settings = Settings(**{**_settings(tmp_path).__dict__, "codex_bypass_sandbox": True})
    client = CodexCliClient(settings)
    conversation = client._conversations[0]

    first_command = client._build_command(conversation, "/tmp/out.txt")
    conversation.session_id = "019e7232-e37d-7ab1-a2f4-9d0d70dfe633"
    resume_command = client._build_command(conversation, "/tmp/out.txt")

    assert "--dangerously-bypass-approvals-and-sandbox" in first_command
    assert "--dangerously-bypass-approvals-and-sandbox" in resume_command
    assert "-s" not in first_command


def test_slot_model_overrides_global_without_changing_session_key(tmp_path):
    """スロットモデルを優先し、モデル変更では保存セッションを分断しない。"""
    settings = _settings(tmp_path)
    first_slot = AgentSlot("作業", "codex", str(tmp_path), model="slot-model-a")
    second_slot = AgentSlot("作業", "codex", str(tmp_path), model="slot-model-b")
    client = CodexCliClient(Settings(**{**settings.__dict__, "agent_slots": (first_slot,)}))

    command = client._build_command(client._conversations[0], "/tmp/out.txt")

    assert command[command.index("-m") + 1] == "slot-model-a"
    assert session_slot_key(first_slot) == session_slot_key(second_slot)


def test_slot_command_and_extra_args_override_codex_defaults(tmp_path):
    """Codexはスロット固有ラッパーと引数で起動できる。"""
    settings = _settings(tmp_path)
    slot = AgentSlot(
        "Codex互換",
        "codex",
        str(tmp_path),
        command="codex-wrapper",
        extra_args=("--custom",),
    )
    client = CodexCliClient(Settings(**{**settings.__dict__, "agent_slots": (slot,)}))

    command = client._build_command(client._conversations[0], "/tmp/out.txt")

    assert command[0] == "codex-wrapper"
    assert "--custom" in command
    assert "--json" in command


def test_extract_text_reads_each_event_format():
    """Codex の各イベント形式から、読み上げる本文だけを取り出す。"""
    from argos.services.agent.providers.codex.events import extract_text

    assert extract_text({"type": "item.completed", "item": {"type": "agent_message", "text": "完了"}}) == "完了"
    assert extract_text({"type": "item.completed", "item": {"type": "command_execution"}}) == ""
    assert extract_text({"type": "event_msg", "payload": "broken"}) == ""
    final = {"type": "event_msg", "payload": {"type": "agent_message", "phase": "final_answer", "message": "答え"}}
    assert extract_text(final) == "答え"
    progress = {"type": "event_msg", "payload": {"type": "agent_message", "phase": "commentary", "message": "途中"}}
    assert extract_text(progress) == ""
    done = {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "最後"}}
    assert extract_text(done) == "最後"
    message = {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "前"}, "broken", {"type": "output_text", "text": "後"}],
        },
    }
    assert extract_text(message) == "前後"
    assert extract_text({"type": "response_item", "payload": {"type": "message", "role": "user"}}) == ""
    assert extract_text({"type": "response_item", "payload": {"type": "message", "role": "assistant"}}) == ""
    assert extract_text({"type": "unknown", "payload": {}}) == ""
