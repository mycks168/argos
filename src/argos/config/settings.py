"""アプリ全体の設定値（環境変数から読んだ平らな項目）と、スロットごとの既定値の決め方。"""

from __future__ import annotations

from dataclasses import dataclass

from argos.config.agent_slot import AgentSlot, AgentUsageCommand
from argos.config.defaults import (
    DEFAULT_AGENT_PROGRESS_START_PHRASES,
    DEFAULT_AGENT_PROGRESS_WAIT_PHRASES,
    DEFAULT_STT_BACKCHANNEL_PHRASES,
    DEFAULT_WAKEWORD_ALIASES,
)
from argos.config.double_click import DoubleClickTiming
from argos.config.groups_view import SettingsGroupsView
from argos.config.input_profiles import InputProfile
from argos.config.wakeword_verify import WakewordVerifyMode


@dataclass(frozen=True)
class Settings(SettingsGroupsView):
    """アプリ全体の設定値。"""

    agent_provider: str
    agent_state_path: str
    agent_slots: tuple[AgentSlot, ...]
    stt_gateway_url: str
    stt_language: str
    stt_gateway_token: str
    tts_filter_url: str
    tts_filter_token: str
    tts_delimiters: str
    voicevox_url: str
    voicevox_speaker: int
    voicevox_sample_rate: int
    voicevox_speed_scale: float
    audio_input_device: str
    audio_output_device: str
    audio_output_card: str
    audio_output_volume: int
    audio_sample_rate: int
    lcd_enabled: bool
    lcd_width: int
    lcd_height: int
    lcd_x_offset: int
    lcd_y_offset: int
    lcd_dc_pin: str
    lcd_cs_pin: str
    lcd_reset_pin: str
    lcd_baudrate: int
    lcd_font_path: str
    lcd_font_size: int
    dashboard_enabled: bool
    dashboard_host: str
    dashboard_port: int
    dashboard_token: str
    ptt_gpio: int | None
    silence_rms_threshold: float
    dry_run: bool
    codex_home: str
    codex_model: str
    codex_sandbox: str
    codex_bypass_sandbox: bool
    codex_approval_policy: str
    codex_extra_args: tuple[str, ...]
    antigravity_command: str
    antigravity_home: str
    antigravity_extra_args: tuple[str, ...]
    ptt_bluetooth_mac: str = ""
    # USBメディアノブのUSB機器ID（例: 514c:8850）。空なら使わない。
    ptt_knob_device: str = ""
    ptt_devices: tuple[InputProfile, ...] = ()
    ptt_double_click: DoubleClickTiming = DoubleClickTiming()
    claude_model: str = ""
    # ダッシュボード閲覧用アクセスキー。空なら閲覧制限なし。
    dashboard_view_key: str = ""
    dashboard_ssl: bool = False
    dashboard_ssl_cert_path: str = "~/.config/argos/tls/dashboard.crt"
    dashboard_ssl_key_path: str = "~/.config/argos/tls/dashboard.key"
    antigravity_model: str = ""
    antigravity_skip_permissions: bool = True
    antigravity_sandbox: bool = False
    antigravity_print_timeout: str = "5m0s"
    antigravity_continue_session: bool = False
    antigravity_resume_saved: bool = False
    antigravity_prompt_prefix: str = ""
    hermes_command: str = "hermes"
    hermes_model: str = ""
    hermes_provider: str = ""
    hermes_toolsets: str = ""
    hermes_skills: str = ""
    hermes_source: str = "argos"
    hermes_pass_session_id: bool = True
    hermes_resume_saved: bool = True
    hermes_extra_args: tuple[str, ...] = ()
    agent_progress_voice: bool = True
    agent_progress_first_delay_seconds: float = 8.0
    agent_progress_interval_seconds: float = 20.0
    agent_progress_start_phrases: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_START_PHRASES
    agent_progress_wait_phrases: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
    agent_default_system_prompt: str = ""
    codex_stream_mode: str = "stream"
    greeting_enabled: bool = True
    greeting_state_path: str = "~/.local/state/argos/greeting-state.json"
    startup_splash_enabled: bool = True
    startup_splash_seconds: float = 3.0
    startup_sound_enabled: bool = True
    auth_enabled: bool = False
    auth_keyword_hash: str = ""
    auth_trust_seconds: int = 1800
    auth_failure_threshold: int = 3
    auth_face_enabled: bool = False
    auth_face_samples_dir: str = "~/.local/share/argos/face-auth"
    auth_face_capture_command: str = "rpicam-still --nopreview --timeout 700 --width 640 --height 480 -o {path}"
    auth_face_capture_path: str = "/tmp/argos/auth-face.jpg"
    auth_face_image_rotation: int = 0
    auth_face_threshold: int = 68
    auth_face_min_matches: int = 1
    auth_face_detection_enabled: bool = True
    auth_face_min_detected_faces: int = 1
    auth_face_max_detected_faces: int = 1
    auth_face_detector_model_path: str = "~/.local/share/argos/face-models/face_detection_yunet_2023mar.onnx"
    auth_face_recognizer_model_path: str = "~/.local/share/argos/face-models/face_recognition_sface_2021dec.onnx"
    auth_face_sface_threshold: float = 0.363
    auth_alert_command: str = ""
    auth_warning_sound_enabled: bool = True
    auth_warning_delay_seconds: float = 10.0
    auth_alert_delay_seconds: float = 30.0
    auth_warning_interval_seconds: float = 10.0
    kokoro_voice: str = "jf_alpha"
    kokoro_speed: float = 1.0
    kokoro_repo_id: str = "hexgrad/Kokoro-82M"
    kokoro_sample_rate: int = 24000
    whisper_model_size: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "int8"
    audio_input_devices: tuple[str, ...] = ()
    dashboard_screensaver_seconds: float = 300.0
    dashboard_idle_url: str = ""
    # SP表示で、新しい通知が来たときに通知欄を自動で開いておく秒数。0以下なら自動で開かない。
    dashboard_sp_notice_seconds: float = 8.0
    # 通知を声でも知らせる。運転中など、画面を見られないとき向け。
    notice_speak_enabled: bool = True
    notice_speak_max_chars: int = 60
    notice_speak_interval_seconds: float = 60.0
    notice_phrase_dir: str = "~/.local/state/argos/notice-phrases"
    # Android(Waydroid)のアプリ通知を、ARGOSの通知として知らせる。
    android_notice_enabled: bool = False
    android_notice_interval_seconds: float = 5.0
    # 対象アプリとミュートの条件（YAMLの配列をJSONにしたもの）。
    android_notice_apps_json: str = ""
    android_notice_mute_json: str = ""
    # この文字数を超える本文は、Ollamaで要約して読み上げる。URLが空なら要約しない。
    android_notice_summarize_min_chars: int = 40
    android_notice_ollama_url: str = ""
    android_notice_ollama_model: str = "gemma4:e4b"
    android_notice_summary_timeout_seconds: float = 15.0
    dashboard_default_font_size: str = "medium"
    dashboard_default_layout: str = "standard"
    dashboard_upload_dir: str = "/tmp/argos/uploads"
    dashboard_upload_max_bytes: int = 5 * 1024 * 1024
    dashboard_upload_keep: int = 50
    location_provider: str = "local"
    remote_location_url: str = ""
    remote_location_timeout_seconds: float = 2.0
    remote_location_token: str = ""
    audio_state_path: str = "~/.local/state/argos/audio-state.json"
    # 再生中はARGOSの発話を保留する、他アプリの名前(PipeWireのapplication.name)。空なら監視しない。
    audio_yield_to_apps: tuple[str, ...] = ()
    audio_yield_release_seconds: float = 0.6
    audio_yield_max_hold_seconds: float = 20.0
    agent_runner_url: str = ""
    agent_runner_token: str = ""
    agent_runner_host: str = "127.0.0.1"
    agent_runner_port: int = 28765
    agent_runner_state_dir: str = "~/.local/state/argos/agent-runner"
    # ARGOSへ届け終わったジョブの記録を残す日数。0以下なら消さない。
    agent_runner_job_retention_days: float = 7.0
    remote_argos_timeout_seconds: float = 1800.0
    voicevox_volume_scale: float = 1.0
    voicevox_bearer_token: str = ""
    voicevox_accept_opus: bool = False
    stt_gateway_use_opus: bool = False
    stt_gateway_opus_bitrate: str = "24k"
    # WebSocket /stream で録音しながら送り、相槌と最初の返事を受け取る。
    stt_gateway_stream: bool = False
    # 話している最中の相槌の音量（読み上げ音量に対する倍率）。0なら鳴らさない。
    stt_gateway_backchannel_volume: float = 0.5
    # 文字起こしの後、最初の返事（ack）を待つ秒数。過ぎたら従来の開始フレーズにする。
    stt_gateway_ack_timeout_seconds: float = 1.5
    # 調査用に、ストリーミングで送った発話の録音と相槌の記録を残す場所。空なら残さない。
    stt_gateway_debug_recording_dir: str = ""
    # 前の相槌から次の相槌までの最短の間隔（音声上のミリ秒）。
    stt_gateway_backchannel_min_interval_ms: int = 1500
    stt_gateway_backchannel_phrases: tuple[str, ...] = DEFAULT_STT_BACKCHANNEL_PHRASES
    # 届いた相槌を鳴らさずに見送る割合。人も、打てるところで毎回は打たないため。
    stt_gateway_backchannel_skip_rate: float = 0.25
    # 話し始めてからこの時間（音声上のミリ秒）までに届いた相槌は鳴らさない。
    stt_gateway_backchannel_start_delay_ms: int = 2000
    # 高速振り分け（argos.router）。発話をローカルLLMでツールに振り分け、片付くものはエージェントを呼ばない。
    router_enabled: bool = False
    router_mode: str = "shadow"
    router_url: str = "http://localhost:11434"
    router_model: str = "gemma4:e4b"
    router_embedding_model: str = "embeddinggemma"
    router_candidate_limit: int = 5
    router_timeout_seconds: float = 1.5
    router_tool_dirs: tuple[str, ...] = ()
    router_history_limit: int = 5
    extensions_overrides: tuple[str, ...] = ()
    # 相槌を打つまでに続く無音の長さ（ミリ秒）。0なら stt-gateway の既定に任せる。
    stt_gateway_backchannel_silence_ms: int = 0
    tts_cache_enabled: bool = True
    tts_cache_max_chars: int = 30
    tts_cache_max_size_mb: int = 200
    tts_cache_dir: str = "cache/tts"
    agent_usage_commands: tuple[AgentUsageCommand, ...] = ()
    agent_usage_refresh_seconds: float = 300.0
    agent_usage_command_timeout_seconds: float = 5.0
    wifi_status_refresh_seconds: float = 10.0
    wakeword_enabled: bool = False
    listen_mode: str = "wakeword"
    wakeword_model_dir: str = "models/wakeword"
    wakeword_embedding_hef: str = ""
    wakeword_threshold: float = 0.5
    wakeword_capture_sample_rate: int = 16000
    wakeword_interval_seconds: float = 0.05
    wakeword_chunk_ms: int = 80
    wakeword_record_min_seconds: float = 1.0
    wakeword_listen_wait_seconds: float = 3.0
    wakeword_record_max_seconds: float = 60.0
    wakeword_record_silence_seconds: float = 1.0
    wakeword_pre_roll_seconds: float = 3.0
    wakeword_min_actual_seconds: float = 0.2
    wakeword_endpoint_mode: str = "vad"
    wakeword_vad_model_path: str = ""
    wakeword_vad_threshold: float = 0.35
    wakeword_vad_start_seconds: float = 0.16
    wakeword_vad_min_silence_seconds: float = 1.5
    wakeword_vad_check_seconds: float = 0.32
    wakeword_tts_cooldown_seconds: float = 2.0
    wakeword_followup_seconds: float = 3.0
    wakeword_bargein_enabled: bool = False
    wakeword_score_log_path: str = ""
    wakeword_verify: WakewordVerifyMode = "off"
    wakeword_positive_capture: bool = True
    wakeword_intent_ollama_url: str = "http://localhost:11434"
    wakeword_intent_model: str = "gemma4:e4b"
    wakeword_intent_timeout_seconds: float = 1.5
    wakeword_false_positive_capture: bool = True
    wakeword_false_positive_dir: str = "/tmp/argos/wakeword-candidates"
    wakeword_aliases: tuple[str, ...] = DEFAULT_WAKEWORD_ALIASES
    camera_snapshot_path: str = "/tmp/argos/camera-latest.jpg"
    agent_system_prompt: str = ""
    agent_system_prompt_file: str = ""
    agent_system_prompt_state_path: str = "~/.argos/agent-system-prompts.json"
    agent_skills_dir: str = "/opt/argos/skills"
    conversation_history_enabled: bool = False
    conversation_history_path: str = "~/.local/state/argos/conversation-history.json"
    conversation_history_max_messages: int = 100
    conversation_memory_enabled: bool = False
    conversation_memory_path: str = "~/.local/state/argos/conversation-memory.json"


def resolve_agent_slot_model(settings: Settings, slot: AgentSlot) -> str:
    """スロット固有値を優先し、provider全体設定を後方互換の既定値として返す。"""
    if slot.model.strip():
        return slot.model.strip()
    provider_models = {
        "codex": settings.codex_model,
        "claude": settings.claude_model,
        "claudecode": settings.claude_model,
        "antigravity": settings.antigravity_model,
        "hermes": settings.hermes_model,
    }
    return provider_models.get(slot.provider.strip().lower(), "").strip()


def resolve_agent_slot_command(settings: Settings, slot: AgentSlot) -> str:
    """スロット固有コマンドを優先し、providerの既定コマンドを返す。"""
    if slot.command.strip():
        return slot.command.strip()
    provider = slot.provider.strip().lower()
    commands = {
        "codex": "codex",
        "claude": "claude",
        "claudecode": "claude",
        "antigravity": settings.antigravity_command,
        "hermes": settings.hermes_command,
    }
    return commands.get(provider, "")


def resolve_agent_slot_extra_args(settings: Settings, slot: AgentSlot) -> tuple[str, ...]:
    """スロット固有引数を優先し、provider全体の追加引数を返す。"""
    if slot.extra_args:
        return slot.extra_args
    provider = slot.provider.strip().lower()
    extra_args = {
        "codex": settings.codex_extra_args,
        "antigravity": settings.antigravity_extra_args,
        "hermes": settings.hermes_extra_args,
    }
    return extra_args.get(provider, ())
