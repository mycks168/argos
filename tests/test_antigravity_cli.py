import json
from pathlib import Path

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.services.agent.providers.antigravity.cli import (
    AntigravityCliClient,
    _count_lines,
    _extract_latest_done_planner_response,
)
from argos.services.agent.session_store import slot_key as session_slot_key


def _settings(tmp_path: Path) -> Settings:
    """テスト用の最小設定を返す。"""
    cwd = tmp_path / "work"
    cwd.mkdir()
    return Settings(
        agent_provider="antigravity",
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
        agent_slots=(AgentSlot("AG", "antigravity", str(cwd)),),
        codex_home="",
        codex_model="",
        codex_sandbox="workspace-write",
        codex_bypass_sandbox=False,
        codex_approval_policy="on-request",
        codex_extra_args=(),
        antigravity_command="/tmp/agy",
        antigravity_home=str(tmp_path / "antigravity-home"),
        antigravity_extra_args=("--x",),
        antigravity_skip_permissions=True,
        antigravity_sandbox=True,
        antigravity_print_timeout="30s",
        antigravity_continue_session=False,
        antigravity_resume_saved=False,
        antigravity_prompt_prefix="",
    )


class FakeStdout:
    """1文字ずつ読める標準出力。"""

    def __init__(self, text: str) -> None:
        """出力文字列を初期化する。"""
        self._text = text
        self._index = 0

    def read(self, size: int = 1) -> str:
        """指定サイズ分の文字を返す。"""
        if self._index >= len(self._text):
            return ""
        value = self._text[self._index : self._index + size]
        self._index += size
        return value


class FakeStderr:
    """空の標準エラー。"""

    def read(self) -> str:
        """標準エラー文字列を返す。"""
        return ""


def _write_transcript(settings: Settings, conversation_id: str, entries: list[dict]) -> None:
    """Antigravity transcript のテストデータを書き込む。"""
    path = (
        Path(settings.antigravity_home)
        / "brain"
        / conversation_id
        / ".system_generated"
        / "logs"
        / "transcript_full.jsonl"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
        encoding="utf-8",
    )


def test_antigravity_ask_stream_saves_conversation(monkeypatch, tmp_path):
    """transcriptから回答を読み、最新会話IDをArgos状態へ保存する。"""
    settings = _settings(tmp_path)
    slot = AgentSlot("AG", "antigravity", settings.agent_slots[0].cwd, model="Gemini Test")
    settings = Settings(
        **{**settings.__dict__, "agent_slots": (slot,), "antigravity_continue_session": True}
    )
    calls = []

    class FakeProc:
        def __init__(self, command, cwd):
            self.command = command
            self.cwd = cwd
            self.returncode = 0

        def communicate(self):
            cache_path = Path(settings.antigravity_home) / "cache" / "last_conversations.json"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({settings.agent_slots[0].cwd: "conv-1"}), encoding="utf-8")
            _write_transcript(
                settings,
                "conv-1",
                [
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "過去の応答"},
                    {"source": "MODEL", "type": "VIEW_FILE", "status": "DONE", "content": "表示"},
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "応答"},
                ],
            )
            calls.append((self.command, self.cwd))
            return "過去の応答\n応答\n", ""

    def fake_popen(command, stdout, stderr, text, cwd, env, bufsize):
        return FakeProc(command, cwd)

    monkeypatch.setattr("argos.services.agent.providers.antigravity.cli.subprocess.Popen", fake_popen)

    client = AntigravityCliClient(settings)

    assert "".join(client.ask_stream("こんにちは")) == "応答"
    assert calls[0][0] == [
        "/tmp/agy",
        "--dangerously-skip-permissions",
        "--sandbox",
        "--print-timeout",
        "30s",
        "--model",
        "Gemini Test",
        "--agent",
        "argos-voice",
        "--output-format",
        "json",
        "--x",
        "--print",
        "こんにちは",
    ]
    assert calls[0][1] == settings.agent_slots[0].cwd
    assert "conv-1" in Path(settings.agent_state_path).read_text(encoding="utf-8")


def test_antigravity_json_output_without_cache_or_transcript_and_reset(monkeypatch, tmp_path):
    """JSON標準出力から直接conversation_idと回答を取得し、reset_current後は新しい会話IDへ切り替わる。"""
    settings = _settings(tmp_path)
    slot = AgentSlot("AG-fast", "antigravity", settings.agent_slots[0].cwd, model="gemini-4-hydrogen-medium")
    settings = Settings(
        **{
            **settings.__dict__,
            "agent_slots": (slot,),
            "antigravity_continue_session": True,
            "antigravity_resume_saved": True,
        }
    )
    # 古いlast_conversations.jsonが壊れていたり古いIDを残していてもJSON出力を優先することを確認
    cache_path = Path(settings.antigravity_home) / "cache" / "last_conversations.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text('{"success":true,"message":"Already on the latest version."}', encoding="utf-8")

    commands: list[list[str]] = []
    outputs = [
        json.dumps({"conversation_id": "conv-json-1", "status": "SUCCESS", "response": "1回目の回答\n"}),
        json.dumps({"conversation_id": "conv-json-2", "status": "SUCCESS", "response": "リセット後の回答\n"}),
    ]

    class FakeProc:
        returncode = 0

        def communicate(self):
            return outputs.pop(0), ""

    def fake_popen(command, stdout, stderr, text, cwd, env, bufsize):
        commands.append(command)
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.antigravity.cli.subprocess.Popen", fake_popen)

    client = AntigravityCliClient(settings)
    assert client.ask("初回") == "1回目の回答"
    assert "--conversation" not in commands[0]
    assert json.loads(Path(settings.agent_state_path).read_text(encoding="utf-8"))[session_slot_key(slot)] == "conv-json-1"

    # リセットを実行するとメモリ上もファイル上も会話IDが消える
    client.reset_current()
    assert json.loads(Path(settings.agent_state_path).read_text(encoding="utf-8")) == {}

    # リセット直後の呼び出しは --conversation を付けずに新規会話を開始し、新しい会話IDを保存する
    assert client.ask("リセット後") == "リセット後の回答"
    assert "--conversation" not in commands[1]
    assert json.loads(Path(settings.agent_state_path).read_text(encoding="utf-8"))[session_slot_key(slot)] == "conv-json-2"


def test_antigravity_slot_command_and_args_override_global(tmp_path):
    """Antigravityもスロット固有ラッパーと引数を優先する。"""
    settings = _settings(tmp_path)
    slot = AgentSlot(
        "AG互換",
        "antigravity",
        settings.agent_slots[0].cwd,
        command="agy-wrapper",
        extra_args=("--slot-option",),
    )
    client = AntigravityCliClient(Settings(**{**settings.__dict__, "agent_slots": (slot,)}))

    command = client._build_command(client._conversations[0], "確認")

    assert command[0] == "agy-wrapper"
    assert "--slot-option" in command
    assert "--x" not in command


def test_antigravity_uses_cached_conversation(monkeypatch, tmp_path):
    """保存済み会話IDの復元が有効なら継続会話として起動する。"""
    settings = _settings(tmp_path)
    settings = Settings(
        **{
            **settings.__dict__,
            "antigravity_continue_session": True,
            "antigravity_resume_saved": True,
        }
    )
    Path(settings.agent_state_path).parent.mkdir(parents=True, exist_ok=True)
    Path(settings.agent_state_path).write_text(
        json.dumps({session_slot_key(settings.agent_slots[0]): "conv-cache"}),
        encoding="utf-8",
    )
    _write_transcript(
        settings,
        "conv-cache",
        [{"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "古い応答"}],
    )
    calls = []

    class FakeProc:
        returncode = 0

        def communicate(self):
            _write_transcript(
                settings,
                "conv-cache",
                [
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "古い応答"},
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "応答"},
                ],
            )
            return "古い応答\n応答\n", ""

    def fake_popen(command, stdout, stderr, text, cwd, env, bufsize):
        calls.append(command)
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.antigravity.cli.subprocess.Popen", fake_popen)

    client = AntigravityCliClient(settings)
    assert client.ask("続き") == "応答"
    assert "--conversation" in calls[0]
    assert "conv-cache" in calls[0]


def test_antigravity_does_not_continue_by_default(monkeypatch, tmp_path):
    """既定では保存済み会話IDがあっても新規会話として起動する。"""
    settings = _settings(tmp_path)
    settings = Settings(**{**settings.__dict__, "antigravity_resume_saved": True})
    Path(settings.agent_state_path).parent.mkdir(parents=True, exist_ok=True)
    Path(settings.agent_state_path).write_text(
        json.dumps({session_slot_key(settings.agent_slots[0]): "conv-cache"}),
        encoding="utf-8",
    )
    calls = []

    class FakeProc:
        returncode = 0

        def communicate(self):
            cache_path = Path(settings.antigravity_home) / "cache" / "last_conversations.json"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({settings.agent_slots[0].cwd: "conv-new"}), encoding="utf-8")
            _write_transcript(
                settings,
                "conv-new",
                [{"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "応答"}],
            )
            return "応答\n", ""

    def fake_popen(command, stdout, stderr, text, cwd, env, bufsize):
        calls.append(command)
        return FakeProc()

    monkeypatch.setattr("argos.services.agent.providers.antigravity.cli.subprocess.Popen", fake_popen)

    client = AntigravityCliClient(settings)
    assert client.ask("新しい質問") == "応答"
    assert "--conversation" not in calls[0]
    assert "conv-cache" in Path(settings.agent_state_path).read_text(encoding="utf-8")


def test_extract_latest_done_planner_response_ignores_tool_rows(tmp_path):
    """追加行の末尾から本文ありの完了PLANNER_RESPONSEだけを返す。"""
    path = tmp_path / "transcript_full.jsonl"
    path.write_text(
        "\n".join(
            json.dumps(entry, ensure_ascii=False)
            for entry in [
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "古い応答"},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": []},
                {"source": "MODEL", "type": "VIEW_FILE", "status": "DONE", "content": "表示"},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "今回の応答"},
            ]
        ),
        encoding="utf-8",
    )

    assert _extract_latest_done_planner_response(path, 1) == "今回の応答"


def test_transcript_reader_tolerates_invalid_utf8_bytes(tmp_path):
    """transcriptに不正なバイトが混ざっていても回答抽出を継続する。"""
    path = tmp_path / "transcript_full.jsonl"
    path.write_bytes(
        b'{"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","content":"old"}\n'
        + b'{"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","content":"bad \\x95 row"}\n'
        + '{"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","content":"今回の応答"}\n'.encode()
    )

    assert _count_lines(path) == 3
    assert _extract_latest_done_planner_response(path, 1) == "今回の応答"
