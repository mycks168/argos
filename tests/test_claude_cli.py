import json
from pathlib import Path

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.services.agent.providers.claude.cli import ClaudeCliClient
from argos.services.agent.session_store import slot_key as session_slot_key
from argos.services.agent.voice_hint import VOICE_SYSTEM_INSTRUCTION


def _settings(tmp_path: Path) -> Settings:
    """テスト用の最小設定を返す。"""
    cwd = tmp_path / "work"
    cwd.mkdir()
    return Settings(
        agent_provider="claude",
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
        agent_slots=(AgentSlot("Claude", "claude", str(cwd)),),
        codex_home="",
        codex_model="",
        codex_sandbox="workspace-write",
        codex_bypass_sandbox=False,
        codex_approval_policy="on-request",
        codex_extra_args=(),
        antigravity_command="/tmp/agy",
        antigravity_home="~/.gemini/antigravity-cli",
        antigravity_extra_args=(),
    )


def test_claude_ask_stream_generates_and_saves_session_id(monkeypatch, tmp_path):
    """Claudeの初回呼び出し時に新規セッションIDを自動生成して保存することを確認する。"""
    base = _settings(tmp_path)
    slot = AgentSlot("Claude", "claude", base.agent_slots[0].cwd, model="opus")
    settings = Settings(**{**base.__dict__, "agent_slots": (slot,)})
    calls = []

    class FakeProc:
        returncode = 0

        def wait(self):
            return 0

        @property
        def stdout(self):
            lines = [
                '{"type":"system","subtype":"init"}',
                '{"type":"stream_event","event":{"type":"message_start"}}',
                '{"type":"stream_event","event":{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}}',
                '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"こんに"}}}',
                '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"ちは"}}}',
                '{"type":"stream_event","event":{"type":"content_block_stop","index":0}}',
                '{"type":"stream_event","event":{"type":"message_stop"}}',
                '{"type":"result","result":"こんにちは","total_cost_usd":0.001,"usage":{"inputTokens":10,"outputTokens":5}}',
            ]
            return lines

        @property
        def stderr(self):
            return None

    def fake_popen(command, stdin, stdout, stderr, text, cwd):
        calls.append((command, cwd))
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.claude.cli.subprocess.Popen", fake_popen)
    client = ClaudeCliClient(settings)

    # 1. 応答確認
    prompt = "--meeting の使い方を確認して"
    assert client.ask(prompt) == "こんにちは"

    # 2. 実行コマンドと引数確認
    command, cwd = calls[0]
    assert cwd == settings.agent_slots[0].cwd
    assert "--session-id" in command
    assert command[command.index("--model") + 1] == "opus"
    assert command[-2:] == ["--", prompt]
    # 生成されたUUIDを取り出す
    session_id_idx = command.index("--session-id") + 1
    session_id = command[session_id_idx]

    # 3. セッションIDがファイルに保存されているか確認
    state_data = json.loads(Path(settings.agent_state_path).read_text(encoding="utf-8"))
    assert state_data[session_slot_key(settings.agent_slots[0])] == session_id


def test_claude_uses_slot_command_and_extra_args(monkeypatch, tmp_path):
    """ClaudeはOllama等のスロット専用ラッパーと引数で起動する。"""
    base = _settings(tmp_path)
    slot = AgentSlot(
        "Claude Ollama",
        "claude",
        base.agent_slots[0].cwd,
        command="claude-ollama",
        extra_args=("--mcp-config", "/tmp/searxng.json"),
    )
    settings = Settings(**{**base.__dict__, "agent_slots": (slot,)})
    calls: list[list[str]] = []

    class FakeProc:
        """正常終了するClaudeプロセスを再現する。"""

        def __init__(self) -> None:
            """固定の標準出力と標準エラーを初期化する。"""
            self.stdout = ['{"type":"result","result":"完了"}']
            self.stderr = None

        def wait(self) -> int:
            """正常終了コードを返す。"""
            return 0

    def fake_popen(command, **_kwargs):
        """起動引数を保存して固定プロセスを返す。"""
        calls.append(command)
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.claude.cli.shutil.which", lambda _command: None)
    monkeypatch.setattr("argos.services.agent.providers.claude.cli.subprocess.Popen", fake_popen)

    assert ClaudeCliClient(settings).ask("確認") == "完了"
    assert calls[0][0] == "claude-ollama"
    assert calls[0][calls[0].index("--mcp-config") + 1] == "/tmp/searxng.json"
    # 音声で話す指示は、呼び出しのたびにシステム指示として渡す（依頼の文には混ぜない）。
    assert calls[0][calls[0].index("--append-system-prompt") + 1] == VOICE_SYSTEM_INSTRUCTION
    assert calls[0][-1] == "確認"


def test_claude_uses_result_when_stream_has_no_text(monkeypatch, tmp_path):
    """差分イベントが空でもresult本文を最終応答として返す。"""
    settings = _settings(tmp_path)

    class FakeProc:
        """Claude CLIの空ストリームと最終結果を再現する。"""

        def wait(self):
            """正常終了を返す。"""
            return 0

        @property
        def stdout(self):
            """本文差分を含まないNDJSONを返す。"""
            return [
                '{"type":"system","subtype":"init"}',
                '{"type":"result","result":"最終回答です","total_cost_usd":0.001}',
            ]

        @property
        def stderr(self):
            """標準エラーがないことを返す。"""
            return None

    monkeypatch.setattr(
        "argos.services.agent.providers.claude.cli.subprocess.Popen",
        lambda *args, **kwargs: FakeProc(),
    )

    assert ClaudeCliClient(settings).ask("確認") == "最終回答です"


def test_claude_uses_saved_session(monkeypatch, tmp_path):
    """保存済みのセッションIDがある場合に--resumeが使われることを確認する。"""
    settings = _settings(tmp_path)
    Path(settings.agent_state_path).parent.mkdir(parents=True, exist_ok=True)

    saved_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    Path(settings.agent_state_path).write_text(
        json.dumps({session_slot_key(settings.agent_slots[0]): saved_uuid}),
        encoding="utf-8",
    )

    calls = []

    class FakeProc:
        returncode = 0

        def wait(self):
            return 0

        @property
        def stdout(self):
            return [
                '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"続きです"}}}',
            ]

        @property
        def stderr(self):
            return None

    def fake_popen(command, stdin, stdout, stderr, text, cwd):
        calls.append(command)
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.claude.cli.subprocess.Popen", fake_popen)
    client = ClaudeCliClient(settings)

    assert client.ask("続き") == "続きです"
    assert "--resume" in calls[0]
    assert saved_uuid in calls[0]


def test_claude_reset_current(monkeypatch, tmp_path):
    """reset_currentがセッションIDを完全にクリアすることを確認する。"""
    settings = _settings(tmp_path)
    client = ClaudeCliClient(settings)

    # セッションIDを擬似的にロード・保存しておく
    slot_key = session_slot_key(settings.agent_slots[0])
    client._store.save(slot_key, "some-uuid")

    # リセットの実行
    client.reset_current()

    # セッションファイルの中身が空になっているか確認
    state_data = json.loads(Path(settings.agent_state_path).read_text(encoding="utf-8"))
    assert slot_key not in state_data


def test_stream_output_skips_lines_that_are_not_text_deltas():
    """壊れた行・JSON の配列・本文の差分でないイベントは、差分として扱わない。"""
    from argos.services.agent.providers.claude.cli import _StreamOutput

    output = _StreamOutput()

    assert output.read_line("not json") == ""
    assert output.read_line("[1, 2]") == ""
    assert output.read_line('{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"input_json_delta"}}}') == ""
    assert output.read_line('{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"あ"}}}') == "あ"
    assert output.read_line('{"type":"result","result":"あい"}') == ""
    assert (output.streamed_text, output.result_text) == ("あ", "あい")


def test_claude_ask_stream_failure_resets_session_and_raises(monkeypatch, tmp_path):
    """claude が失敗で終わったら、セッションを捨てて標準エラーの末尾付きで例外にする。"""
    import io

    import pytest

    class FakeProc:
        stdout = iter(())
        stderr = io.StringIO("x" * 1500 + "boom")

        def wait(self):
            return 1

    monkeypatch.setattr("argos.services.agent.providers.claude.cli.subprocess.Popen", lambda *a, **k: FakeProc())
    client = ClaudeCliClient(_settings(tmp_path))

    with pytest.raises(RuntimeError, match="claude-cli エラー 1") as error:
        client.ask("こんにちは")

    assert str(error.value).endswith("boom") and len(str(error.value)) < 1100
    assert client._conversations[0].session_id == ""
