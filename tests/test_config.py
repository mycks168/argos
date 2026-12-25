import json
from pathlib import Path

import pytest

from argos.config.agent_slot import AgentSlot
from argos.config.double_click import DoubleClickTiming
from argos.config.groups import GreetingSettings, StartupSettings, group_from_flat
from argos.config.loading import load_settings
from argos.config.settings import (
    resolve_agent_slot_command,
    resolve_agent_slot_extra_args,
    resolve_agent_slot_model,
)


def test_input_device_profiles_load_from_environment(monkeypatch):
    """入力機器の製品IDと個別割り当てを設定へ渡す。"""
    monkeypatch.setenv("ARGOS_PTT_DEVICES_JSON", '[{"id":"1:2","bindings":{"KEY_F13":"ptt"}}]')
    settings = load_settings()
    assert settings.ptt_devices[0].id == "0001:0002"
    assert settings.ptt_devices[0].bindings[183].action == "ptt"


def test_backchannel_volume_can_be_raised(monkeypatch):
    """相槌の音量だけを変更できる。"""
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_VOLUME", "0.7")
    assert load_settings().stt_gateway_backchannel_volume == 0.7


@pytest.fixture(autouse=True)
def _clear_unified_slots(monkeypatch):
    """各テストが実機config.yamlのスロット設定に影響されないようにする。"""
    monkeypatch.delenv("ARGOS_AGENT_SLOTS_JSON", raising=False)


def test_load_default_slot(monkeypatch):
    monkeypatch.delenv("ARGOS_AGENT_SLOT_1", raising=False)
    monkeypatch.delenv("ARGOS_CODEX_SLOT_1", raising=False)
    monkeypatch.setenv("ARGOS_AGENT_CWD", "/tmp/work")
    monkeypatch.setenv("ARGOS_AGENT_SLOT_NAME", "作業")

    settings = load_settings()

    assert settings.agent_slots[0].name == "作業"
    assert settings.agent_slots[0].provider == "codex"
    assert settings.agent_slots[0].cwd == "/tmp/work"


def test_load_wakeword_followup_seconds(monkeypatch):
    """追いかけ受付の秒数を読み込む。既定は3秒。"""
    monkeypatch.delenv("ARGOS_WAKEWORD_FOLLOWUP_SECONDS", raising=False)
    assert load_settings().wakeword_followup_seconds == 3.0

    monkeypatch.setenv("ARGOS_WAKEWORD_FOLLOWUP_SECONDS", "5.5")
    assert load_settings().wakeword_followup_seconds == 5.5


def test_load_vad_listen_mode(monkeypatch):
    """物理ミュート運用向けのVAD常時受付設定を読み込む。"""
    monkeypatch.setenv("ARGOS_LISTEN_MODE", "VAD")
    monkeypatch.setenv("ARGOS_WAKEWORD_VAD_START_SECONDS", "0.24")

    settings = load_settings()

    assert settings.listen_mode == "vad"
    assert settings.wakeword_vad_start_seconds == 0.24


def test_load_wakeword_bargein_enabled(monkeypatch):
    """バージイン有効フラグを読み込む。既定は無効。"""
    monkeypatch.delenv("ARGOS_WAKEWORD_BARGEIN_ENABLED", raising=False)
    assert load_settings().wakeword_bargein_enabled is False

    monkeypatch.setenv("ARGOS_WAKEWORD_BARGEIN_ENABLED", "true")
    assert load_settings().wakeword_bargein_enabled is True


def test_load_agent_provider(monkeypatch):
    """LLMエージェントプロバイダーを読み込む。"""
    monkeypatch.setenv("ARGOS_AGENT_PROVIDER", "codex")

    settings = load_settings()

    assert settings.agent_provider == "codex"


def test_load_agent_runner_settings(monkeypatch):
    """Agent Runner接続設定を読み込む。"""
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_URL", "http://127.0.0.1:28765")
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_TOKEN", "runner-token")
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_HOST", "127.0.0.2")
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_PORT", "28766")
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_STATE_DIR", "/tmp/runner")

    settings = load_settings()

    assert settings.agent_runner_url == "http://127.0.0.1:28765"
    assert settings.agent_runner_token == "runner-token"
    assert settings.agent_runner_host == "127.0.0.2"
    assert settings.agent_runner_port == 28766
    assert settings.agent_runner_state_dir == "/tmp/runner"


def test_load_remote_argos_timeout(monkeypatch):
    """リモートARGOSの長時間応答待ち設定を読み込む。"""
    monkeypatch.setenv("ARGOS_REMOTE_ARGOS_TIMEOUT_SECONDS", "0")

    assert load_settings().remote_argos_timeout_seconds == 0.0


def test_load_agent_usage_commands(monkeypatch):
    """エージェント別の利用枠取得コマンドを読み込む。"""
    monkeypatch.setenv("ARGOS_AGENT_USAGE_COMMAND_CODEX", "/tmp/codex-usage")
    monkeypatch.setenv("ARGOS_AGENT_USAGE_COMMAND_ANTIGRAVITY", "/tmp/agy-usage")
    monkeypatch.setenv("ARGOS_AGENT_USAGE_REFRESH_SECONDS", "60")
    monkeypatch.setenv("ARGOS_AGENT_USAGE_TIMEOUT_SECONDS", "3")

    settings = load_settings()
    commands = {command.provider: command.command for command in settings.agent_usage_commands}

    assert commands["codex"] == "/tmp/codex-usage"
    assert commands["antigravity"] == "/tmp/agy-usage"
    assert "timeout_seconds" not in commands
    assert settings.agent_usage_refresh_seconds == 60
    assert settings.agent_usage_command_timeout_seconds == 3


def test_load_wifi_status_refresh_seconds(monkeypatch):
    """Wi-Fi状態の更新間隔を読み込む。"""
    monkeypatch.setenv("ARGOS_WIFI_STATUS_REFRESH_SECONDS", "15")

    settings = load_settings()

    assert settings.wifi_status_refresh_seconds == 15


def test_load_empty_ptt_gpio_disables_gpio(monkeypatch):
    """PTT GPIOが空ならGPIO入力を無効化する。"""
    monkeypatch.setenv("ARGOS_PTT_GPIO", "")

    settings = load_settings()

    assert settings.ptt_gpio is None


def test_load_ptt_gpio_number(monkeypatch):
    """PTT GPIOにBCM番号があれば整数として読み込む。"""
    monkeypatch.setenv("ARGOS_PTT_GPIO", "17")

    settings = load_settings()

    assert settings.ptt_gpio == 17


def test_ptt_double_click_timing_defaults_when_unset(monkeypatch):
    """ダブルクリックの判定時間を書かなければ、既定値で判定する。"""
    monkeypatch.delenv("ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS", raising=False)
    monkeypatch.delenv("ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS", raising=False)

    assert load_settings().ptt.double_click == DoubleClickTiming()


def test_load_ptt_double_click_timing(monkeypatch):
    """反応の遅いボタン向けに延ばしたダブルクリックの判定時間を読み込む。"""
    monkeypatch.setenv("ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS", "0.6")
    monkeypatch.setenv("ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS", "0.8")

    assert load_settings().ptt.double_click == DoubleClickTiming(max_press_seconds=0.6, max_gap_seconds=0.8)


def test_load_bluetooth_media_address(monkeypatch):
    """Bluetoothメディアボタンの機器アドレスを読み込む。"""
    monkeypatch.setenv("ARGOS_PTT_BLUETOOTH_MAC", " DC:2C:26:08:75:08 ")

    assert load_settings().ptt_bluetooth_mac == "DC:2C:26:08:75:08"


def test_load_agent_system_prompt_settings(monkeypatch):
    """エージェント共通システムプロンプト設定を読み込む。"""
    monkeypatch.setenv("ARGOS_AGENT_SYSTEM_PROMPT", "追加指示")
    monkeypatch.setenv("ARGOS_AGENT_SYSTEM_PROMPT_FILE", "/tmp/argos-prompt.md")
    monkeypatch.setenv("ARGOS_AGENT_SYSTEM_PROMPT_STATE_PATH", "/tmp/argos-prompt-state.json")
    monkeypatch.setenv("ARGOS_AGENT_SKILLS_DIR", "/tmp/skills")

    settings = load_settings()

    assert settings.agent_system_prompt == "追加指示"
    assert settings.agent_system_prompt_file == "/tmp/argos-prompt.md"
    assert settings.agent_system_prompt_state_path == "/tmp/argos-prompt-state.json"
    assert settings.agent_skills_dir == "/tmp/skills"


def test_load_wakeword_score_log_path(monkeypatch):
    """ウェイクワードスコアログの出力先を読み込む。"""
    monkeypatch.setenv("ARGOS_WAKEWORD_SCORE_LOG_PATH", "/tmp/argos/wakeword-score.log")

    settings = load_settings()

    assert settings.wakeword_score_log_path == "/tmp/argos/wakeword-score.log"


def test_load_wakeword_false_positive_settings(monkeypatch):
    """ウェイクワード誤検知候補の保存設定を読み込む。"""
    monkeypatch.setenv("ARGOS_WAKEWORD_FALSE_POSITIVE_CAPTURE", "false")
    monkeypatch.setenv("ARGOS_WAKEWORD_FALSE_POSITIVE_DIR", "/tmp/wakeword-candidates")

    settings = load_settings()

    assert settings.wakeword_false_positive_capture is False
    assert settings.wakeword_false_positive_dir == "/tmp/wakeword-candidates"


def test_load_default_slot_uses_pi_home(monkeypatch):
    monkeypatch.delenv("ARGOS_AGENT_SLOT_1", raising=False)
    monkeypatch.delenv("ARGOS_CODEX_SLOT_1", raising=False)
    monkeypatch.delenv("ARGOS_AGENT_CWD", raising=False)
    monkeypatch.delenv("ARGOS_CODEX_CWD", raising=False)
    monkeypatch.setenv("ARGOS_AGENT_SLOT_NAME", "作業")

    settings = load_settings()

    assert settings.agent_slots[0].cwd == "/opt/argos"


def test_load_numbered_slots(monkeypatch):
    monkeypatch.setenv("ARGOS_AGENT_SLOT_1", "一番,codex,/tmp/a")
    monkeypatch.setenv("ARGOS_AGENT_SLOT_2", "二番,antigravity,/tmp/b")
    monkeypatch.delenv("ARGOS_AGENT_SLOT_3", raising=False)

    settings = load_settings()

    assert [slot.name for slot in settings.agent_slots] == ["一番", "二番"]
    assert settings.agent_slots[0].provider == "codex"
    assert settings.agent_slots[1].provider == "antigravity"
    assert settings.agent_slots[1].cwd == "/tmp/b"


def test_load_unified_local_and_remote_slots_in_order(monkeypatch):
    """YAML由来の統合スロットはローカル・リモートの順序を維持する。"""
    monkeypatch.setenv(
        "ARGOS_AGENT_SLOTS_JSON",
        json.dumps(
            [
                {
                    "type": "remote",
                    "name": "自宅",
                    "url": "https://home.example/",
                    "token": "secret",
                    "remote_name": "作業",
                    "remote_provider": "codex",
                    "ptt_cycle": False,
                },
                {
                    "type": "local",
                    "name": "車載",
                    "provider": "claude",
                    "cwd": "/opt/argos",
                    "command": "/home/argos/.local/bin/claude-ollama",
                    "extra_args": ["--mcp-config", "/tmp/searxng.json"],
                },
            ]
        ),
    )

    settings = load_settings()

    assert [slot.name for slot in settings.agent_slots] == ["自宅", "車載"]
    assert settings.agent_slots[0].provider == "remote"
    assert settings.agent_slots[0].remote_url == "https://home.example"
    assert settings.agent_slots[0].remote_token == "secret"
    assert settings.agent_slots[0].ptt_cycle is False
    assert settings.agent_slots[1].provider == "claude"
    assert settings.agent_slots[1].command == "/home/argos/.local/bin/claude-ollama"
    assert settings.agent_slots[1].extra_args == ("--mcp-config", "/tmp/searxng.json")


def test_load_numbered_slots_with_voicevox_speaker(monkeypatch):
    """スロットごとのVOICEVOX話者IDを読み込む。"""
    monkeypatch.setenv("ARGOS_AGENT_SLOT_1", "一番,codex,/tmp/a,8")
    monkeypatch.setenv("ARGOS_AGENT_SLOT_2", "二番,antigravity,/tmp/b,14")
    monkeypatch.delenv("ARGOS_AGENT_SLOT_3", raising=False)

    settings = load_settings()

    assert settings.agent_slots[0].voicevox_speaker == 8
    assert settings.agent_slots[1].voicevox_speaker == 14


def test_load_numbered_slots_with_model_keeps_old_formats(monkeypatch):
    """5項目目のモデルを読み、従来の3・4項目形式も維持する。"""
    monkeypatch.setenv("ARGOS_AGENT_SLOT_1", "作業,codex,/tmp/a,8,gpt-test")
    monkeypatch.setenv("ARGOS_AGENT_SLOT_2", "調査,claude,/tmp/b,,opus")
    monkeypatch.setenv("ARGOS_AGENT_SLOT_3", "既存,antigravity,/tmp/c,14")
    monkeypatch.delenv("ARGOS_AGENT_SLOT_4", raising=False)

    settings = load_settings()

    assert settings.agent_slots[0].model == "gpt-test"
    assert settings.agent_slots[1].model == "opus"
    assert settings.agent_slots[1].voicevox_speaker is None
    assert settings.agent_slots[2].model == ""
    assert settings.agent_slots[2].voicevox_speaker == 14


def test_resolve_agent_slot_model_prefers_slot_and_falls_back_to_global(monkeypatch):
    """スロットモデルを優先し、未指定なら既存の全体設定を使う。"""
    monkeypatch.setenv("ARGOS_CODEX_MODEL", "global-codex")
    monkeypatch.setenv("ARGOS_CLAUDE_MODEL", "global-claude")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_MODEL", "global-agy")

    settings = load_settings()

    assert resolve_agent_slot_model(settings, AgentSlot("A", "codex", "/tmp", model="slot-codex")) == "slot-codex"
    assert resolve_agent_slot_model(settings, AgentSlot("B", "codex", "/tmp")) == "global-codex"
    assert resolve_agent_slot_model(settings, AgentSlot("C", "claude", "/tmp")) == "global-claude"
    assert resolve_agent_slot_model(settings, AgentSlot("D", "antigravity", "/tmp")) == "global-agy"


def test_resolve_slot_command_and_extra_args_prefers_slot(monkeypatch):
    """実行コマンドと追加引数もスロット固有値を優先する。"""
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_COMMAND", "global-agy")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_EXTRA_ARGS", "--global")
    settings = load_settings()
    slot = AgentSlot(
        "ローカル",
        "antigravity",
        "/tmp",
        command="custom-agy",
        extra_args=("--slot",),
    )

    assert resolve_agent_slot_command(settings, slot) == "custom-agy"
    assert resolve_agent_slot_extra_args(settings, slot) == ("--slot",)
    assert resolve_agent_slot_command(settings, AgentSlot("既定", "antigravity", "/tmp")) == "global-agy"
    assert resolve_agent_slot_extra_args(settings, AgentSlot("既定", "antigravity", "/tmp")) == ("--global",)


def test_load_slot_rejects_non_list_extra_args(monkeypatch):
    """追加引数を文字列で指定した設定は起動前に拒否する。"""
    monkeypatch.setenv(
        "ARGOS_AGENT_SLOTS_JSON",
        json.dumps([{"name": "不正", "provider": "codex", "extra_args": "--json"}]),
    )

    with pytest.raises(ValueError, match="extra_argsは文字列の配列"):
        load_settings()


def test_load_default_slot_voicevox_speaker(monkeypatch):
    """単一既定スロットのVOICEVOX話者IDを読み込む。"""
    monkeypatch.delenv("ARGOS_AGENT_SLOT_1", raising=False)
    monkeypatch.delenv("ARGOS_CODEX_SLOT_1", raising=False)
    monkeypatch.setenv("ARGOS_AGENT_SLOT_VOICEVOX_SPEAKER", "7")

    settings = load_settings()

    assert settings.agent_slots[0].voicevox_speaker == 7


def test_load_legacy_codex_slots(monkeypatch):
    """旧ARGOS_CODEX_SLOT形式を互換読み込みする。"""
    monkeypatch.delenv("ARGOS_AGENT_SLOT_1", raising=False)
    monkeypatch.setenv("ARGOS_CODEX_SLOT_1", "一番,/tmp/a,/tmp/home-a,gpt-5")
    monkeypatch.setenv("ARGOS_CODEX_SLOT_2", "二番,/tmp/b,,")
    monkeypatch.delenv("ARGOS_CODEX_SLOT_3", raising=False)

    settings = load_settings()

    assert [slot.name for slot in settings.agent_slots] == ["一番", "二番"]
    assert [slot.provider for slot in settings.agent_slots] == ["codex", "codex"]
    assert settings.agent_slots[0].cwd == "/tmp/a"
    assert settings.agent_slots[1].cwd == "/tmp/b"


def test_load_tts_delimiters(monkeypatch):
    monkeypatch.setenv("ARGOS_TTS_DELIMITERS", "。！？、")

    settings = load_settings()

    assert settings.tts_delimiters == "。！？、"


def test_load_stt_gateway_token(monkeypatch):
    """STTゲートウェイのBearerトークンを読み込む。"""
    monkeypatch.setenv("STT_GATEWAY_BEARER_TOKEN", "stt-token")

    settings = load_settings()

    assert settings.stt_gateway_token == "stt-token"


def test_load_voicevox_bearer_token(monkeypatch):
    """VOICEVOXのBearerトークンを読み込む。"""
    monkeypatch.setenv("VOICEVOX_BEARER_TOKEN", "voice-token")

    settings = load_settings()

    assert settings.voicevox_bearer_token == "voice-token"


def test_load_voicevox_speed_scale(monkeypatch):
    """VOICEVOXの話速設定を読み込む。"""
    monkeypatch.setenv("VOICEVOX_SPEED_SCALE", "1.1")

    settings = load_settings()

    assert settings.voicevox_speed_scale == 1.1


def test_load_voicevox_volume_scale(monkeypatch):
    """VOICEVOXの音量スケール設定を読み込む。"""
    monkeypatch.setenv("VOICEVOX_VOLUME_SCALE", "1.5")

    settings = load_settings()

    assert settings.voicevox_volume_scale == 1.5


def test_load_audio_input_devices(monkeypatch):
    """複数の録音デバイス候補を読み込む。"""
    monkeypatch.setenv("AUDIO_INPUT_DEVICES", "plughw:CARD=One,DEV=0; plughw:CARD=Two,DEV=0")

    settings = load_settings()

    assert settings.audio_input_devices == ("plughw:CARD=One,DEV=0", "plughw:CARD=Two,DEV=0")


def test_load_audio_state_path(monkeypatch):
    """音量とミュート状態の保存先を読み込む。"""
    monkeypatch.setenv("ARGOS_AUDIO_STATE_PATH", "/tmp/audio-state.json")

    settings = load_settings()

    assert settings.audio_state_path == "/tmp/audio-state.json"


def test_load_wakeword_settings(monkeypatch):
    """ウェイクワード設定を読み込む。"""
    monkeypatch.setenv("ARGOS_WAKEWORD_ENABLED", "true")
    monkeypatch.setenv("ARGOS_WAKEWORD_MODEL_DIR", "/tmp/wakeword")
    monkeypatch.setenv("ARGOS_WAKEWORD_EMBEDDING_HEF", "/tmp/wakeword/embedding.hef")
    monkeypatch.setenv("ARGOS_WAKEWORD_THRESHOLD", "0.7")
    monkeypatch.setenv("ARGOS_WAKEWORD_CAPTURE_SAMPLE_RATE", "48000")
    monkeypatch.setenv("ARGOS_WAKEWORD_INTERVAL_SECONDS", "0.5")
    monkeypatch.setenv("ARGOS_WAKEWORD_CHUNK_MS", "100")
    monkeypatch.setenv("ARGOS_WAKEWORD_RECORD_MIN_SECONDS", "1.5")
    monkeypatch.setenv("ARGOS_WAKEWORD_RECORD_MAX_SECONDS", "9")
    monkeypatch.setenv("ARGOS_WAKEWORD_RECORD_SILENCE_SECONDS", "0.8")
    monkeypatch.setenv("ARGOS_WAKEWORD_PRE_ROLL_SECONDS", "2.5")
    monkeypatch.setenv("ARGOS_WAKEWORD_MIN_ACTUAL_SECONDS", "0.3")
    monkeypatch.setenv("ARGOS_WAKEWORD_ENDPOINT_MODE", "vad")
    monkeypatch.setenv("ARGOS_WAKEWORD_VAD_MODEL", "/tmp/silero.onnx")
    monkeypatch.setenv("ARGOS_WAKEWORD_VAD_THRESHOLD", "0.4")
    monkeypatch.setenv("ARGOS_WAKEWORD_VAD_MIN_SILENCE_SECONDS", "1.2")
    monkeypatch.setenv("ARGOS_WAKEWORD_VAD_CHECK_SECONDS", "0.2")
    monkeypatch.setenv("ARGOS_WAKEWORD_TTS_COOLDOWN_SECONDS", "1.7")
    monkeypatch.setenv("ARGOS_WAKEWORD_VERIFY", "WakeWord")
    monkeypatch.setenv("ARGOS_WAKEWORD_POSITIVE_CAPTURE", "false")
    monkeypatch.setenv("ARGOS_WAKEWORD_INTENT_OLLAMA_URL", "http://gpu:11434")
    monkeypatch.setenv("ARGOS_WAKEWORD_INTENT_MODEL", "gemma4:e2b")
    monkeypatch.setenv("ARGOS_WAKEWORD_INTENT_TIMEOUT_SECONDS", "0.9")

    settings = load_settings()

    assert settings.wakeword_enabled is True
    assert settings.wakeword_model_dir == "/tmp/wakeword"
    assert settings.wakeword_embedding_hef == "/tmp/wakeword/embedding.hef"
    assert settings.wakeword_threshold == 0.7
    assert settings.wakeword_capture_sample_rate == 48000
    assert settings.wakeword_interval_seconds == 0.5
    assert settings.wakeword_chunk_ms == 100
    assert settings.wakeword_record_min_seconds == 1.5
    assert settings.wakeword_record_max_seconds == 9
    assert settings.wakeword_record_silence_seconds == 0.8
    assert settings.wakeword_pre_roll_seconds == 2.5
    assert settings.wakeword_min_actual_seconds == 0.3
    assert settings.wakeword_endpoint_mode == "vad"
    assert settings.wakeword_vad_model_path == "/tmp/silero.onnx"
    assert settings.wakeword_vad_threshold == 0.4
    assert settings.wakeword_vad_min_silence_seconds == 1.2
    assert settings.wakeword_vad_check_seconds == 0.2
    assert settings.wakeword_tts_cooldown_seconds == 1.7
    assert settings.wakeword_verify == "wakeword"
    assert settings.wakeword_positive_capture is False
    assert settings.wakeword_intent_ollama_url == "http://gpu:11434"
    assert settings.wakeword_intent_model == "gemma4:e2b"
    assert settings.wakeword_intent_timeout_seconds == 0.9


def test_load_argos_input_devices_from_comma_text(monkeypatch):
    """ARGOS_INPUT_DEVICESでもALSAデバイス文字列を壊さず読み込む。"""
    monkeypatch.delenv("AUDIO_INPUT_DEVICES", raising=False)
    monkeypatch.delenv("ARGOS_AUDIO_INPUT_DEVICES", raising=False)
    monkeypatch.setenv("ARGOS_INPUT_DEVICES", "plughw:CARD=One,DEV=0, plughw:CARD=Two,DEV=0")

    settings = load_settings()

    assert settings.audio_input_devices == ("plughw:CARD=One,DEV=0", "plughw:CARD=Two,DEV=0")


def test_load_kokoro_settings(monkeypatch):
    """Kokoroフォールバック設定を読み込む。"""
    monkeypatch.setenv("ARGOS_KOKORO_VOICE", "jf_alpha")
    monkeypatch.setenv("ARGOS_KOKORO_SPEED", "1.2")
    monkeypatch.setenv("ARGOS_KOKORO_REPO_ID", "repo")
    monkeypatch.setenv("ARGOS_KOKORO_SAMPLE_RATE", "24000")

    settings = load_settings()

    assert settings.kokoro_voice == "jf_alpha"
    assert settings.kokoro_speed == 1.2
    assert settings.kokoro_repo_id == "repo"
    assert settings.kokoro_sample_rate == 24000


def test_load_whisper_settings(monkeypatch):
    """faster-whisperフォールバック設定を読み込む。"""
    monkeypatch.setenv("ARGOS_WHISPER_MODEL_SIZE", "small")
    monkeypatch.setenv("ARGOS_WHISPER_DEVICE", "cpu")
    monkeypatch.setenv("ARGOS_WHISPER_COMPUTE_TYPE", "int8")

    settings = load_settings()

    assert settings.whisper_model_size == "small"
    assert settings.whisper_device == "cpu"
    assert settings.whisper_compute_type == "int8"


def test_load_antigravity_settings(monkeypatch):
    """Antigravity CLI設定を読み込む。"""
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_COMMAND", "/tmp/agy")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_HOME", "/tmp/ag-home")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_EXTRA_ARGS", "--x --y")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_SKIP_PERMISSIONS", "true")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_SANDBOX", "true")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_PRINT_TIMEOUT", "30s")
    monkeypatch.setenv("ARGOS_ANTIGRAVITY_CONTINUE_SESSION", "true")

    settings = load_settings()

    assert settings.antigravity_command == "/tmp/agy"
    assert settings.antigravity_home == "/tmp/ag-home"
    assert settings.antigravity_extra_args == ("--x", "--y")
    assert settings.antigravity_skip_permissions is True
    assert settings.antigravity_sandbox is True
    assert settings.antigravity_print_timeout == "30s"
    assert settings.antigravity_continue_session is True


def test_load_hermes_settings(monkeypatch):
    """Hermes Agent CLI設定を読み込む。"""
    monkeypatch.setenv("ARGOS_HERMES_COMMAND", "/tmp/hermes")
    monkeypatch.setenv("ARGOS_HERMES_MODEL", "model-a")
    monkeypatch.setenv("ARGOS_HERMES_PROVIDER", "provider-a")
    monkeypatch.setenv("ARGOS_HERMES_TOOLSETS", "tools-a")
    monkeypatch.setenv("ARGOS_HERMES_SKILLS", "skills-a")
    monkeypatch.setenv("ARGOS_HERMES_SOURCE", "argos-test")
    monkeypatch.setenv("ARGOS_HERMES_PASS_SESSION_ID", "false")
    monkeypatch.setenv("ARGOS_HERMES_RESUME_SAVED", "false")
    monkeypatch.setenv("ARGOS_HERMES_EXTRA_ARGS", "--x --y")

    settings = load_settings()

    assert settings.hermes_command == "/tmp/hermes"
    assert settings.hermes_model == "model-a"
    assert settings.hermes_provider == "provider-a"
    assert settings.hermes_toolsets == "tools-a"
    assert settings.hermes_skills == "skills-a"
    assert settings.hermes_source == "argos-test"
    assert settings.hermes_pass_session_id is False
    assert settings.hermes_resume_saved is False
    assert settings.hermes_extra_args == ("--x", "--y")


def test_load_agent_progress_settings(monkeypatch):
    monkeypatch.setenv("ARGOS_AGENT_PROGRESS_VOICE", "false")
    monkeypatch.setenv("ARGOS_AGENT_PROGRESS_FIRST_DELAY_SECONDS", "3")
    monkeypatch.setenv("ARGOS_AGENT_PROGRESS_INTERVAL_SECONDS", "7")

    settings = load_settings()

    assert settings.agent_progress_voice is False
    assert settings.agent_progress_first_delay_seconds == 3
    assert settings.agent_progress_interval_seconds == 7


def test_load_agent_progress_settings_falls_back_to_codex_env(monkeypatch):
    """旧 ARGOS_CODEX_PROGRESS_* も後方互換で読み込む。"""
    # 新しい名前が設定されていると旧名より優先される。実機のconfig.yamlが読み込まれていても、
    # 結果が変わらないよう、新しい名前を消してから確かめる。
    monkeypatch.delenv("ARGOS_AGENT_PROGRESS_VOICE", raising=False)
    monkeypatch.delenv("ARGOS_AGENT_PROGRESS_INTERVAL_SECONDS", raising=False)
    monkeypatch.setenv("ARGOS_CODEX_PROGRESS_VOICE", "false")
    monkeypatch.setenv("ARGOS_CODEX_PROGRESS_INTERVAL_SECONDS", "9")

    settings = load_settings()

    assert settings.agent_progress_voice is False
    assert settings.agent_progress_interval_seconds == 9


def test_load_agent_progress_phrases_and_wakeword_aliases(monkeypatch):
    """進捗フレーズとウェイクワード別名を環境変数で上書きできる。"""
    monkeypatch.setenv("ARGOS_AGENT_PROGRESS_START_PHRASES", "はじめるよ；ちょっと待って")
    monkeypatch.setenv("ARGOS_AGENT_PROGRESS_WAIT_PHRASES", "まだだよ")
    monkeypatch.setenv("ARGOS_WAKEWORD_ALIASES", "ジャービス, jarvis")

    settings = load_settings()

    assert settings.agent_progress_start_phrases == ("はじめるよ", "ちょっと待って")
    assert settings.agent_progress_wait_phrases == ("まだだよ",)
    assert settings.wakeword_aliases == ("ジャービス", "jarvis")


def test_load_greeting_settings(monkeypatch):
    """発話時挨拶の設定を読み込む。"""
    monkeypatch.setenv("ARGOS_GREETING_ENABLED", "false")
    monkeypatch.setenv("ARGOS_GREETING_STATE_PATH", "/tmp/greeting.json")

    settings = load_settings()

    assert settings.greeting_enabled is False
    assert settings.greeting_state_path == "/tmp/greeting.json"
    assert settings.greeting == GreetingSettings(enabled=False, state_path="/tmp/greeting.json")


def test_load_startup_settings(monkeypatch):
    """起動演出の設定を読み込む。"""
    monkeypatch.setenv("ARGOS_STARTUP_SPLASH_ENABLED", "false")
    monkeypatch.setenv("ARGOS_STARTUP_SPLASH_SECONDS", "1.5")
    monkeypatch.setenv("ARGOS_STARTUP_SOUND_ENABLED", "false")

    settings = load_settings()

    assert settings.startup_splash_enabled is False
    assert settings.startup_splash_seconds == 1.5
    assert settings.startup_sound_enabled is False
    assert settings.startup == StartupSettings(splash_enabled=False, splash_seconds=1.5, sound_enabled=False)


def test_group_from_flat_collects_prefixed_fields():
    """接頭辞つきの項目だけを集めて分野のクラスを作る。"""
    source = type("Source", (), {"greeting_enabled": True, "greeting_state_path": "/tmp/g.json", "other": 1})()

    assert group_from_flat(GreetingSettings, source, "greeting_") == GreetingSettings(enabled=True, state_path="/tmp/g.json")


def test_load_auth_settings(monkeypatch):
    """本人確認の設定を読み込む。"""
    monkeypatch.setenv("ARGOS_AUTH_ENABLED", "true")
    monkeypatch.setenv("ARGOS_AUTH_KEYWORD_HASH", "hash")
    monkeypatch.setenv("ARGOS_AUTH_TRUST_SECONDS", "60")
    monkeypatch.setenv("ARGOS_AUTH_FAILURE_THRESHOLD", "2")
    monkeypatch.setenv("ARGOS_AUTH_FACE_ENABLED", "true")
    monkeypatch.setenv("ARGOS_AUTH_FACE_SAMPLES_DIR", "/tmp/faces")
    monkeypatch.setenv("ARGOS_AUTH_FACE_CAPTURE_COMMAND", "echo {path}")
    monkeypatch.setenv("ARGOS_AUTH_FACE_CAPTURE_PATH", "/tmp/face.jpg")
    monkeypatch.setenv("ARGOS_AUTH_FACE_IMAGE_ROTATION", "90")
    monkeypatch.setenv("ARGOS_AUTH_FACE_THRESHOLD", "12")
    monkeypatch.setenv("ARGOS_AUTH_FACE_MIN_MATCHES", "2")
    monkeypatch.setenv("ARGOS_AUTH_FACE_DETECTION_ENABLED", "false")
    monkeypatch.setenv("ARGOS_AUTH_FACE_MIN_DETECTED_FACES", "1")
    monkeypatch.setenv("ARGOS_AUTH_FACE_MAX_DETECTED_FACES", "2")
    monkeypatch.setenv("ARGOS_AUTH_FACE_DETECTOR_MODEL_PATH", "/tmp/yunet.onnx")
    monkeypatch.setenv("ARGOS_AUTH_FACE_RECOGNIZER_MODEL_PATH", "/tmp/sface.onnx")
    monkeypatch.setenv("ARGOS_AUTH_FACE_SFACE_THRESHOLD", "0.5")
    monkeypatch.setenv("ARGOS_AUTH_ALERT_COMMAND", "echo alert")
    monkeypatch.setenv("ARGOS_AUTH_WARNING_SOUND_ENABLED", "false")
    monkeypatch.setenv("ARGOS_AUTH_WARNING_DELAY_SECONDS", "4")
    monkeypatch.setenv("ARGOS_AUTH_ALERT_DELAY_SECONDS", "30")
    monkeypatch.setenv("ARGOS_AUTH_WARNING_INTERVAL_SECONDS", "0.5")

    settings = load_settings()

    assert settings.auth_enabled is True
    assert settings.auth_keyword_hash == "hash"
    assert settings.auth_trust_seconds == 60
    assert settings.auth_failure_threshold == 2
    assert settings.auth_face_enabled is True
    assert settings.auth_face_samples_dir == "/tmp/faces"
    assert settings.auth_face_capture_command == "echo {path}"
    assert settings.auth_face_capture_path == "/tmp/face.jpg"
    assert settings.auth_face_image_rotation == 90
    assert settings.auth_face_threshold == 12
    assert settings.auth_face_min_matches == 2
    assert settings.auth_face_detection_enabled is False
    assert settings.auth_face_min_detected_faces == 1
    assert settings.auth_face_max_detected_faces == 2
    assert settings.auth_face_detector_model_path == "/tmp/yunet.onnx"
    assert settings.auth_face_recognizer_model_path == "/tmp/sface.onnx"
    assert settings.auth_face_sface_threshold == 0.5
    assert settings.auth_alert_command == "echo alert"
    assert settings.auth_warning_sound_enabled is False
    assert settings.auth_warning_delay_seconds == 4
    assert settings.auth_alert_delay_seconds == 30
    assert settings.auth_warning_interval_seconds == 0.5


def test_load_codex_bypass_sandbox(monkeypatch):
    monkeypatch.setenv("ARGOS_CODEX_BYPASS_SANDBOX", "true")

    settings = load_settings()

    assert settings.codex_bypass_sandbox is True


def test_load_lcd_settings(monkeypatch):
    monkeypatch.setenv("ARGOS_LCD_ENABLED", "true")
    monkeypatch.setenv("ARGOS_LCD_WIDTH", "76")
    monkeypatch.setenv("ARGOS_LCD_HEIGHT", "284")
    monkeypatch.setenv("ARGOS_LCD_X_OFFSET", "82")
    monkeypatch.setenv("ARGOS_LCD_Y_OFFSET", "18")
    monkeypatch.setenv("ARGOS_LCD_FONT_PATH", "/tmp/ipag.ttf")

    settings = load_settings()

    assert settings.lcd_enabled is True
    assert settings.lcd_width == 76
    assert settings.lcd_height == 284
    assert settings.lcd_x_offset == 82
    assert settings.lcd_y_offset == 18
    assert settings.lcd_font_path == "/tmp/ipag.ttf"


def test_load_dashboard_settings(monkeypatch):
    monkeypatch.setenv("ARGOS_DASHBOARD_ENABLED", "true")
    monkeypatch.setenv("ARGOS_DASHBOARD_HOST", "0.0.0.0")
    monkeypatch.setenv("ARGOS_DASHBOARD_PORT", "9876")
    monkeypatch.setenv("ARGOS_DASHBOARD_TOKEN", "secret")
    monkeypatch.setenv("ARGOS_DASHBOARD_VIEW_KEY", "viewkey")
    monkeypatch.setenv("ARGOS_DASHBOARD_SSL", "true")
    monkeypatch.setenv("ARGOS_DASHBOARD_SSL_CERT_PATH", "/tmp/dashboard.crt")
    monkeypatch.setenv("ARGOS_DASHBOARD_SSL_KEY_PATH", "/tmp/dashboard.key")
    monkeypatch.setenv("ARGOS_DASHBOARD_SCREENSAVER_SECONDS", "12.5")
    monkeypatch.setenv("ARGOS_DASHBOARD_IDLE_URL", "https://display.test/")
    monkeypatch.setenv("ARGOS_DASHBOARD_DEFAULT_FONT_SIZE", "small")
    monkeypatch.setenv("ARGOS_DASHBOARD_DEFAULT_LAYOUT", "sp")
    monkeypatch.setenv("ARGOS_LOCATION_PROVIDER", "remote")
    monkeypatch.setenv("ARGOS_REMOTE_LOCATION_URL", "http://example.test/gps")
    monkeypatch.setenv("ARGOS_REMOTE_LOCATION_TIMEOUT_SECONDS", "1.5")

    settings = load_settings()

    assert settings.dashboard_enabled is True
    assert settings.dashboard_host == "0.0.0.0"
    assert settings.dashboard_port == 9876
    assert settings.dashboard_token == "secret"
    assert settings.dashboard_view_key == "viewkey"
    assert settings.dashboard_ssl is True
    assert settings.dashboard_ssl_cert_path == "/tmp/dashboard.crt"
    assert settings.dashboard_ssl_key_path == "/tmp/dashboard.key"
    assert settings.dashboard_screensaver_seconds == 12.5
    assert settings.dashboard_idle_url == "https://display.test/"
    assert settings.dashboard_default_font_size == "small"
    assert settings.dashboard_default_layout == "sp"
    assert settings.location_provider == "remote"
    assert settings.remote_location_url == "http://example.test/gps"
    assert settings.remote_location_timeout_seconds == 1.5


def test_load_audio_yield_settings(monkeypatch):
    """他アプリの再生中に発話を保留する設定を読み込む。"""
    monkeypatch.setenv("AUDIO_YIELD_TO_APPS", "Waydroid, Other App")
    monkeypatch.setenv("AUDIO_YIELD_RELEASE_SECONDS", "1.5")
    monkeypatch.setenv("AUDIO_YIELD_MAX_HOLD_SECONDS", "30")

    settings = load_settings()

    assert settings.audio_yield_to_apps == ("Waydroid", "Other App")
    assert settings.audio_yield_release_seconds == 1.5
    assert settings.audio_yield_max_hold_seconds == 30.0


def test_audio_yield_defaults_to_disabled(monkeypatch):
    """既定では他アプリの監視をしない。"""
    for name in ("AUDIO_YIELD_TO_APPS", "AUDIO_YIELD_RELEASE_SECONDS", "AUDIO_YIELD_MAX_HOLD_SECONDS"):
        monkeypatch.delenv(name, raising=False)

    settings = load_settings()

    assert settings.audio_yield_to_apps == ()
    assert (settings.audio_yield_release_seconds, settings.audio_yield_max_hold_seconds) == (0.6, 20.0)


def test_load_dashboard_sp_notice_seconds(monkeypatch):
    """SP表示で通知欄を自動で開く秒数を読み込む。未設定は8秒。"""
    monkeypatch.delenv("ARGOS_DASHBOARD_SP_NOTICE_SECONDS", raising=False)
    assert load_settings().dashboard_sp_notice_seconds == 8.0
    monkeypatch.setenv("ARGOS_DASHBOARD_SP_NOTICE_SECONDS", "15")
    assert load_settings().dashboard_sp_notice_seconds == 15.0


def test_load_notice_speech_settings(monkeypatch):
    """通知の読み上げの設定を読み込む。既定は、有効・60文字・60秒間隔。"""
    for name in ("ARGOS_NOTICE_SPEAK", "ARGOS_NOTICE_SPEAK_MAX_CHARS", "ARGOS_NOTICE_SPEAK_INTERVAL_SECONDS", "ARGOS_NOTICE_PHRASE_DIR"):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert (settings.notice_speak_enabled, settings.notice_speak_max_chars, settings.notice_speak_interval_seconds) == (True, 60, 60.0)
    assert settings.notice_phrase_dir == "~/.local/state/argos/notice-phrases"

    monkeypatch.setenv("ARGOS_NOTICE_SPEAK", "false")
    monkeypatch.setenv("ARGOS_NOTICE_SPEAK_MAX_CHARS", "30")
    monkeypatch.setenv("ARGOS_NOTICE_SPEAK_INTERVAL_SECONDS", "10")
    monkeypatch.setenv("ARGOS_NOTICE_PHRASE_DIR", "/tmp/phrases")
    settings = load_settings()
    assert (settings.notice_speak_enabled, settings.notice_speak_max_chars, settings.notice_speak_interval_seconds) == (False, 30, 10.0)
    assert settings.notice_phrase_dir == "/tmp/phrases"


def test_android_notice_settings(monkeypatch):
    """Androidの通知の設定を読み込む。既定では無効で、要約はgemma4:e4b・40文字から。"""
    for name in ("ENABLED", "APPS_JSON", "MUTE_JSON", "OLLAMA_URL", "OLLAMA_MODEL", "SUMMARIZE_MIN_CHARS"):
        monkeypatch.delenv(f"ARGOS_NOTICE_ANDROID_{name}", raising=False)
    settings = load_settings()
    assert settings.android_notice_enabled is False
    assert settings.android_notice_ollama_model == "gemma4:e4b"
    assert settings.android_notice_summarize_min_chars == 40

    monkeypatch.setenv("ARGOS_NOTICE_ANDROID_ENABLED", "true")
    monkeypatch.setenv("ARGOS_NOTICE_ANDROID_OLLAMA_URL", "http://ollama.example:11434")
    monkeypatch.setenv("ARGOS_NOTICE_ANDROID_SUMMARY_TIMEOUT_SECONDS", "9")
    settings = load_settings()
    assert settings.android_notice_enabled is True
    assert settings.android_notice_ollama_url == "http://ollama.example:11434"
    assert settings.android_notice_summary_timeout_seconds == 9.0


def test_agent_runner_job_retention_days(monkeypatch):
    """届け終わったジョブを残す日数は、既定で7日。設定で変えられる。"""
    monkeypatch.delenv("ARGOS_AGENT_RUNNER_JOB_RETENTION_DAYS", raising=False)
    assert load_settings().agent_runner_job_retention_days == 7.0
    monkeypatch.setenv("ARGOS_AGENT_RUNNER_JOB_RETENTION_DAYS", "3")
    assert load_settings().agent_runner_job_retention_days == 3.0


def test_load_stt_stream_settings(monkeypatch):
    """ストリーミングの設定を読み込み、音量と待ち時間を範囲に収める。"""
    for name in ("STT_GATEWAY_STREAM", "STT_GATEWAY_BACKCHANNEL_VOLUME", "STT_GATEWAY_ACK_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert settings.stt_gateway_stream is False
    assert settings.stt_gateway_backchannel_volume == 0.5
    assert settings.stt_gateway_ack_timeout_seconds == 1.5

    monkeypatch.setenv("STT_GATEWAY_STREAM", "true")
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_VOLUME", "3")
    monkeypatch.setenv("STT_GATEWAY_ACK_TIMEOUT_SECONDS", "-1")
    settings = load_settings()
    assert settings.stt_gateway_stream is True
    assert settings.stt_gateway_backchannel_volume == 1.0
    assert settings.stt_gateway_ack_timeout_seconds == 0.0


def test_load_stt_backchannel_options(monkeypatch):
    """相槌の間隔・文言を読み込み、stt-gateway が受け付ける範囲にそろえる。"""
    for name in (
        "STT_GATEWAY_BACKCHANNEL_MIN_INTERVAL_MS",
        "STT_GATEWAY_BACKCHANNEL_PHRASES",
        "STT_GATEWAY_BACKCHANNEL_START_DELAY_MS",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert settings.stt_gateway_backchannel_start_delay_ms == 2000
    assert settings.stt_gateway_backchannel_min_interval_ms == 1500
    assert settings.stt_gateway_backchannel_phrases == ("そっか", "なるほど", "うん")

    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_MIN_INTERVAL_MS", "99999")
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_PHRASES", ";".join(["はい", "あ" * 21] + [f"え{i}" for i in range(12)]))
    settings = load_settings()
    assert settings.stt_gateway_backchannel_min_interval_ms == 60000
    assert settings.stt_gateway_backchannel_phrases[0] == "はい"
    assert len(settings.stt_gateway_backchannel_phrases) == 10
    assert "あ" * 21 not in settings.stt_gateway_backchannel_phrases

    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_PHRASES", "あ" * 21)
    assert load_settings().stt_gateway_backchannel_phrases == ("そっか", "なるほど", "うん")


def test_load_stt_backchannel_start_delay(monkeypatch):
    """話し始めてから相槌を鳴らさない時間を読み込み、負の値は0にする。"""
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_START_DELAY_MS", "-5")
    assert load_settings().stt_gateway_backchannel_start_delay_ms == 0
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_START_DELAY_MS", "1200")
    assert load_settings().stt_gateway_backchannel_start_delay_ms == 1200


def test_load_stt_backchannel_skip_rate(monkeypatch):
    """相槌を見送る割合を読み込み、0〜1にそろえる。"""
    monkeypatch.delenv("STT_GATEWAY_BACKCHANNEL_SKIP_RATE", raising=False)
    assert load_settings().stt_gateway_backchannel_skip_rate == 0.25
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_SKIP_RATE", "1.5")
    assert load_settings().stt_gateway_backchannel_skip_rate == 1.0
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_SKIP_RATE", "-1")
    assert load_settings().stt_gateway_backchannel_skip_rate == 0.0


def test_load_stt_backchannel_silence_ms(monkeypatch):
    """相槌を打つまでの無音の長さを読み込み、0〜2000にそろえる。"""
    monkeypatch.delenv("STT_GATEWAY_BACKCHANNEL_SILENCE_MS", raising=False)
    assert load_settings().stt_gateway_backchannel_silence_ms == 0
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_SILENCE_MS", "120")
    assert load_settings().stt_gateway_backchannel_silence_ms == 120

    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_SILENCE_MS", "-1")
    assert load_settings().stt_gateway_backchannel_silence_ms == 0
    monkeypatch.setenv("STT_GATEWAY_BACKCHANNEL_SILENCE_MS", "99999")
    assert load_settings().stt_gateway_backchannel_silence_ms == 2000


GROUP_PREFIXES = {
    "lcd": "lcd_",
    "greeting": "greeting_",
    "startup": "startup_",
    "voicevox": "voicevox_",
    "kokoro": "kokoro_",
    "whisper": "whisper_",
    "tts": "tts_",
    "notice": "notice_",
    "audio": "audio_",
    "ptt": "ptt_",
    "stt": "stt_",
    "router": "router_",
    "extensions": "extensions_",
    "dashboard": "dashboard_",
    "android_notice": "android_notice_",
    "auth": "auth_",
    "wakeword": "wakeword_",
    "codex": "codex_",
    "antigravity": "antigravity_",
    "hermes": "hermes_",
    "agent_runner": "agent_runner_",
    "agent_progress": "agent_progress_",
    "agent_usage": "agent_usage_",
    "conversation_history": "conversation_history_",
    "conversation_memory": "conversation_memory_",
    "remote_location": "remote_location_",
    "agent": "agent_",
}


@pytest.mark.parametrize(("prop", "prefix"), GROUP_PREFIXES.items())
def test_settings_groups_match_flat_fields(prop, prefix):
    """分野のクラスは、接頭辞つきの項目の値をそのまま持つ。"""
    import dataclasses

    settings = load_settings()
    group = getattr(settings, prop)

    for field in dataclasses.fields(group):
        assert getattr(group, field.name) == getattr(settings, prefix + field.name)


def test_audio_input_devices_empty_when_unset(monkeypatch):
    """録音デバイスの環境変数がどれもなければ、候補は空になる。"""
    from argos.config.loading import _load_audio_input_devices

    for name in ("AUDIO_INPUT_DEVICES", "ARGOS_AUDIO_INPUT_DEVICES", "ARGOS_INPUT_DEVICES", "ARGOS_INPUT_DEVICE"):
        monkeypatch.delenv(name, raising=False)
    assert _load_audio_input_devices() == ()


def test_ensure_runtime_dirs_creates_tmp_dir():
    """実行時の一時フォルダを作る。すでにあっても失敗しない。"""
    from argos.config.loading import ensure_runtime_dirs

    ensure_runtime_dirs()
    ensure_runtime_dirs()
    assert Path("/tmp/argos").is_dir()


def test_router_mode_rejects_unknown(monkeypatch):
    """振り分けの動かし方は shadow か active だけを受け付ける。"""
    from argos.config.loading import _router_mode

    monkeypatch.setenv("ARGOS_ROUTER_MODE", "turbo")
    with pytest.raises(ValueError, match="shadowかactive"):
        _router_mode()
