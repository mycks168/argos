"""ARGOS の設定読み込み。"""

from __future__ import annotations

import os
from pathlib import Path

from argos.config.agent_slot_loading import load_agent_slots, load_agent_usage_commands
from argos.config.defaults import (
    DEFAULT_AGENT_PROGRESS_START_PHRASES,
    DEFAULT_AGENT_PROGRESS_WAIT_PHRASES,
    DEFAULT_STT_BACKCHANNEL_PHRASES,
    DEFAULT_WAKEWORD_ALIASES,
)
from argos.config.double_click import DoubleClickTiming
from argos.config.env_values import (
    bool_env,
    bool_env_with_fallback,
    float_env_with_fallback,
    optional_int,
    split_aliases,
    split_device_env,
    split_phrases,
)
from argos.config.extensions import tool_overrides
from argos.config.input_profiles import parse_profiles
from argos.config.settings import Settings
from argos.config.wakeword_verify import parse_verify_mode
from argos.yaml_config import apply_yaml_environment

_PROCESS_ENVIRONMENT = set(os.environ)
apply_yaml_environment(None, _PROCESS_ENVIRONMENT)


def _ptt_double_click_timing() -> DoubleClickTiming:
    """PTTのダブルクリック判定時間を読み込む。未設定の項目は既定値にする。"""
    defaults = DoubleClickTiming()
    return DoubleClickTiming(
        max_press_seconds=float(
            os.environ.get("ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS", str(defaults.max_press_seconds))
        ),
        max_gap_seconds=float(os.environ.get("ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS", str(defaults.max_gap_seconds))),
    )


# stt-gateway が受け付ける相槌の文言の上限（個数・1つの長さ）。超えると発話が始まらないため手前でそろえる。
STT_BACKCHANNEL_MAX_PHRASES = 10
STT_BACKCHANNEL_MAX_PHRASE_CHARS = 20


def _stt_backchannel_phrases() -> tuple[str, ...]:
    """相槌の文言を読み込み、stt-gateway が受け付ける個数と長さにそろえる。"""
    phrases = split_phrases("STT_GATEWAY_BACKCHANNEL_PHRASES", DEFAULT_STT_BACKCHANNEL_PHRASES)
    usable = tuple(phrase for phrase in phrases if len(phrase) <= STT_BACKCHANNEL_MAX_PHRASE_CHARS)
    return usable[:STT_BACKCHANNEL_MAX_PHRASES] or DEFAULT_STT_BACKCHANNEL_PHRASES


def _stt_backchannel_silence_ms() -> int:
    """相槌を打つまでに続く無音の長さ（ミリ秒）を読み込む。0なら stt-gateway の既定に任せる。"""
    value = int(os.environ.get("STT_GATEWAY_BACKCHANNEL_SILENCE_MS", "0"))
    return min(2000, max(0, value))


ROUTER_MODES = ("shadow", "active")


def _router_mode() -> str:
    """高速振り分けの動かし方を読む。shadow=判断だけ記録、active=ツールで実行する。"""
    value = os.environ.get("ARGOS_ROUTER_MODE", "shadow").strip().lower() or "shadow"
    if value not in ROUTER_MODES:
        raise ValueError("router.modeはshadowかactiveで指定してください")
    return value


def _router_tool_dirs() -> tuple[str, ...]:
    """ツール定義を探す場所を読む。空なら既定（skills と ~/.config/argos/router-tools）。"""
    raw = os.environ.get("ARGOS_ROUTER_TOOL_DIRS", "")
    return tuple(part.strip() for part in raw.replace("\n", ";").split(";") if part.strip())


def _stt_backchannel_skip_rate() -> float:
    """相槌を見送る割合を読み込み、0〜1にそろえる。"""
    value = float(os.environ.get("STT_GATEWAY_BACKCHANNEL_SKIP_RATE", "0.25"))
    return min(1.0, max(0.0, value))


def _normalize_layout(value: str) -> str:
    """ダッシュボードレイアウト名を正規化する ("standard" または "sp")。"""
    val = (value or "").strip().lower()
    if val in ("sp", "mobile"):
        return "sp"
    return "standard"


def _load_audio_input_devices() -> tuple[str, ...]:
    """互換の環境変数名から録音デバイス候補を読み込む。"""
    for name in ("AUDIO_INPUT_DEVICES", "ARGOS_AUDIO_INPUT_DEVICES", "ARGOS_INPUT_DEVICES", "ARGOS_INPUT_DEVICE"):
        devices = split_device_env(name)
        if devices:
            return devices
    return ()


def load_settings() -> Settings:
    """環境変数とconfig.yamlから設定を構築する。"""
    extra_args = tuple(arg for arg in os.environ.get("ARGOS_CODEX_EXTRA_ARGS", "").split() if arg)
    antigravity_extra_args = tuple(arg for arg in os.environ.get("ARGOS_ANTIGRAVITY_EXTRA_ARGS", "").split() if arg)
    hermes_extra_args = tuple(arg for arg in os.environ.get("ARGOS_HERMES_EXTRA_ARGS", "").split() if arg)
    agent_provider = os.environ.get("ARGOS_AGENT_PROVIDER", "codex")
    return Settings(
        agent_provider=agent_provider,
        agent_state_path=os.environ.get("ARGOS_AGENT_STATE_PATH", "~/.argos/agent-sessions.json"),
        agent_slots=load_agent_slots(agent_provider),
        agent_system_prompt=os.environ.get("ARGOS_AGENT_SYSTEM_PROMPT", ""),
        agent_system_prompt_file=os.environ.get("ARGOS_AGENT_SYSTEM_PROMPT_FILE", ""),
        agent_system_prompt_state_path=os.environ.get(
            "ARGOS_AGENT_SYSTEM_PROMPT_STATE_PATH",
            "~/.argos/agent-system-prompts.json",
        ),
        agent_skills_dir=os.environ.get("ARGOS_AGENT_SKILLS_DIR", "/opt/argos/skills"),
        agent_usage_commands=load_agent_usage_commands(),
        agent_usage_refresh_seconds=float(os.environ.get("ARGOS_AGENT_USAGE_REFRESH_SECONDS", "300")),
        agent_usage_command_timeout_seconds=float(
            os.environ.get(
                "ARGOS_AGENT_USAGE_TIMEOUT_SECONDS",
                os.environ.get("ARGOS_AGENT_USAGE_COMMAND_TIMEOUT_SECONDS", "5"),
            )
        ),
        wifi_status_refresh_seconds=float(os.environ.get("ARGOS_WIFI_STATUS_REFRESH_SECONDS", "10")),
        wakeword_enabled=bool_env("ARGOS_WAKEWORD_ENABLED", False),
        listen_mode=os.environ.get("ARGOS_LISTEN_MODE", "wakeword").strip().lower(),
        wakeword_model_dir=os.environ.get("ARGOS_WAKEWORD_MODEL_DIR", "models/wakeword"),
        wakeword_embedding_hef=os.environ.get("ARGOS_WAKEWORD_EMBEDDING_HEF", ""),
        wakeword_threshold=float(os.environ.get("ARGOS_WAKEWORD_THRESHOLD", "0.5")),
        wakeword_capture_sample_rate=int(os.environ.get("ARGOS_WAKEWORD_CAPTURE_SAMPLE_RATE", "16000")),
        wakeword_interval_seconds=float(os.environ.get("ARGOS_WAKEWORD_INTERVAL_SECONDS", "0.05")),
        wakeword_chunk_ms=int(os.environ.get("ARGOS_WAKEWORD_CHUNK_MS", "80")),
        wakeword_record_min_seconds=float(os.environ.get("ARGOS_WAKEWORD_RECORD_MIN_SECONDS", "1.0")),
        wakeword_listen_wait_seconds=float(os.environ.get("ARGOS_WAKEWORD_LISTEN_WAIT_SECONDS", "3.0")),
        wakeword_record_max_seconds=float(os.environ.get("ARGOS_WAKEWORD_RECORD_MAX_SECONDS", "60.0")),
        wakeword_record_silence_seconds=float(os.environ.get("ARGOS_WAKEWORD_RECORD_SILENCE_SECONDS", "1.0")),
        wakeword_pre_roll_seconds=float(os.environ.get("ARGOS_WAKEWORD_PRE_ROLL_SECONDS", "3.0")),
        wakeword_min_actual_seconds=float(os.environ.get("ARGOS_WAKEWORD_MIN_ACTUAL_SECONDS", "0.2")),
        wakeword_endpoint_mode=os.environ.get("ARGOS_WAKEWORD_ENDPOINT_MODE", "vad"),
        wakeword_vad_model_path=os.environ.get("ARGOS_WAKEWORD_VAD_MODEL", ""),
        wakeword_vad_threshold=float(os.environ.get("ARGOS_WAKEWORD_VAD_THRESHOLD", "0.35")),
        wakeword_vad_start_seconds=float(os.environ.get("ARGOS_WAKEWORD_VAD_START_SECONDS", "0.16")),
        wakeword_vad_min_silence_seconds=float(os.environ.get("ARGOS_WAKEWORD_VAD_MIN_SILENCE_SECONDS", "1.5")),
        wakeword_vad_check_seconds=float(os.environ.get("ARGOS_WAKEWORD_VAD_CHECK_SECONDS", "0.32")),
        wakeword_tts_cooldown_seconds=float(os.environ.get("ARGOS_WAKEWORD_TTS_COOLDOWN_SECONDS", "2.0")),
        wakeword_followup_seconds=float(os.environ.get("ARGOS_WAKEWORD_FOLLOWUP_SECONDS", "3.0")),
        wakeword_bargein_enabled=bool_env("ARGOS_WAKEWORD_BARGEIN_ENABLED", False),
        wakeword_score_log_path=os.environ.get("ARGOS_WAKEWORD_SCORE_LOG_PATH", ""),
        wakeword_verify=parse_verify_mode(os.environ.get("ARGOS_WAKEWORD_VERIFY", "off")),
        wakeword_positive_capture=bool_env("ARGOS_WAKEWORD_POSITIVE_CAPTURE", True),
        wakeword_intent_ollama_url=os.environ.get("ARGOS_WAKEWORD_INTENT_OLLAMA_URL", "").strip()
        or "http://localhost:11434",
        wakeword_intent_model=os.environ.get("ARGOS_WAKEWORD_INTENT_MODEL", "").strip() or "gemma4:e4b",
        wakeword_intent_timeout_seconds=float(os.environ.get("ARGOS_WAKEWORD_INTENT_TIMEOUT_SECONDS", "1.5")),
        wakeword_false_positive_capture=bool_env("ARGOS_WAKEWORD_FALSE_POSITIVE_CAPTURE", True),
        wakeword_false_positive_dir=os.environ.get(
            "ARGOS_WAKEWORD_FALSE_POSITIVE_DIR", "/tmp/argos/wakeword-candidates"
        ),
        wakeword_aliases=split_aliases("ARGOS_WAKEWORD_ALIASES", DEFAULT_WAKEWORD_ALIASES),
        camera_snapshot_path=os.environ.get("ARGOS_CAMERA_SNAPSHOT_PATH", "/tmp/argos/camera-latest.jpg"),
        stt_gateway_url=os.environ.get("STT_GATEWAY_URL", ""),
        stt_language=os.environ.get("STT_GATEWAY_LANGUAGE", "ja"),
        stt_gateway_token=os.environ.get("STT_GATEWAY_BEARER_TOKEN", ""),
        stt_gateway_use_opus=bool_env("STT_GATEWAY_USE_OPUS", False),
        stt_gateway_opus_bitrate=os.environ.get("STT_GATEWAY_OPUS_BITRATE", "24k"),
        stt_gateway_stream=bool_env("STT_GATEWAY_STREAM", False),
        stt_gateway_backchannel_volume=min(
            1.0, max(0.0, float(os.environ.get("STT_GATEWAY_BACKCHANNEL_VOLUME", "0.5")))
        ),
        stt_gateway_ack_timeout_seconds=max(0.0, float(os.environ.get("STT_GATEWAY_ACK_TIMEOUT_SECONDS", "1.5"))),
        stt_gateway_debug_recording_dir=os.environ.get("STT_GATEWAY_DEBUG_RECORDING_DIR", ""),
        stt_gateway_backchannel_min_interval_ms=min(
            60000, max(0, int(os.environ.get("STT_GATEWAY_BACKCHANNEL_MIN_INTERVAL_MS", "1500")))
        ),
        stt_gateway_backchannel_phrases=_stt_backchannel_phrases(),
        stt_gateway_backchannel_skip_rate=_stt_backchannel_skip_rate(),
        stt_gateway_backchannel_start_delay_ms=max(
            0, int(os.environ.get("STT_GATEWAY_BACKCHANNEL_START_DELAY_MS", "2000"))
        ),
        router_enabled=bool_env("ARGOS_ROUTER_ENABLED", False),
        router_mode=_router_mode(),
        router_url=os.environ.get("ARGOS_ROUTER_URL", "http://localhost:11434").strip() or "http://localhost:11434",
        router_model=os.environ.get("ARGOS_ROUTER_MODEL", "gemma4:e4b").strip() or "gemma4:e4b",
        router_embedding_model=os.environ.get("ARGOS_ROUTER_EMBEDDING_MODEL", "").strip() or "embeddinggemma",
        router_candidate_limit=min(20, max(1, int(os.environ.get("ARGOS_ROUTER_CANDIDATE_LIMIT", "5")))),
        router_timeout_seconds=min(5.0, max(0.1, float(os.environ.get("ARGOS_ROUTER_TIMEOUT_SECONDS", "1.5")))),
        router_tool_dirs=_router_tool_dirs(),
        router_history_limit=min(20, max(0, int(os.environ.get("ARGOS_ROUTER_HISTORY_LIMIT", "5")))),
        extensions_overrides=tool_overrides(os.environ),
        stt_gateway_backchannel_silence_ms=_stt_backchannel_silence_ms(),
        tts_filter_url=os.environ.get("TTS_FILTER_URL", ""),
        tts_filter_token=os.environ.get("TTS_FILTER_BEARER_TOKEN", ""),
        tts_delimiters=os.environ.get("ARGOS_TTS_DELIMITERS", "。！？!?"),
        voicevox_url=os.environ.get("VOICEVOX_URL", ""),
        voicevox_speaker=int(os.environ.get("VOICEVOX_SPEAKER", "2")),
        voicevox_sample_rate=int(os.environ.get("VOICEVOX_SAMPLE_RATE", "48000")),
        voicevox_speed_scale=float(os.environ.get("VOICEVOX_SPEED_SCALE", "1.0")),
        audio_input_device=os.environ.get("AUDIO_DEVICE", "plughw:CARD=Microphone,DEV=0"),
        audio_input_devices=_load_audio_input_devices(),
        audio_output_device=os.environ.get("AUDIO_OUTPUT_DEVICE", "default"),
        audio_output_card=os.environ.get("AUDIO_OUTPUT_CARD", ""),
        audio_output_volume=int(os.environ.get("AUDIO_OUTPUT_VOLUME", "90")),
        audio_state_path=os.environ.get("ARGOS_AUDIO_STATE_PATH", "~/.local/state/argos/audio-state.json"),
        audio_yield_to_apps=split_aliases("AUDIO_YIELD_TO_APPS", ()),
        audio_yield_release_seconds=float(os.environ.get("AUDIO_YIELD_RELEASE_SECONDS", "0.6")),
        audio_yield_max_hold_seconds=float(os.environ.get("AUDIO_YIELD_MAX_HOLD_SECONDS", "20")),
        agent_runner_url=os.environ.get("ARGOS_AGENT_RUNNER_URL", ""),
        agent_runner_token=os.environ.get("ARGOS_AGENT_RUNNER_TOKEN", ""),
        agent_runner_host=os.environ.get("ARGOS_AGENT_RUNNER_HOST", "127.0.0.1"),
        agent_runner_port=int(os.environ.get("ARGOS_AGENT_RUNNER_PORT", "28765")),
        agent_runner_state_dir=os.environ.get("ARGOS_AGENT_RUNNER_STATE_DIR", "~/.local/state/argos/agent-runner"),
        agent_runner_job_retention_days=float(os.environ.get("ARGOS_AGENT_RUNNER_JOB_RETENTION_DAYS", "7")),
        remote_argos_timeout_seconds=float(os.environ.get("ARGOS_REMOTE_ARGOS_TIMEOUT_SECONDS", "1800")),
        audio_sample_rate=int(os.environ.get("AUDIO_SAMPLE_RATE", "16000")),
        lcd_enabled=bool_env("ARGOS_LCD_ENABLED", False),
        lcd_width=int(os.environ.get("ARGOS_LCD_WIDTH", "76")),
        lcd_height=int(os.environ.get("ARGOS_LCD_HEIGHT", "284")),
        lcd_x_offset=int(os.environ.get("ARGOS_LCD_X_OFFSET", "82")),
        lcd_y_offset=int(os.environ.get("ARGOS_LCD_Y_OFFSET", "18")),
        lcd_dc_pin=os.environ.get("ARGOS_LCD_DC_PIN", "D25"),
        lcd_cs_pin=os.environ.get("ARGOS_LCD_CS_PIN", "D5"),
        lcd_reset_pin=os.environ.get("ARGOS_LCD_RESET_PIN", "D24"),
        lcd_baudrate=int(os.environ.get("ARGOS_LCD_BAUDRATE", "4000000")),
        lcd_font_path=os.environ.get("ARGOS_LCD_FONT_PATH", ""),
        lcd_font_size=int(os.environ.get("ARGOS_LCD_FONT_SIZE", "16")),
        dashboard_enabled=bool_env("ARGOS_DASHBOARD_ENABLED", False),
        dashboard_host=os.environ.get("ARGOS_DASHBOARD_HOST", "127.0.0.1"),
        dashboard_port=int(os.environ.get("ARGOS_DASHBOARD_PORT", "8765")),
        dashboard_token=os.environ.get("ARGOS_DASHBOARD_TOKEN", ""),
        dashboard_view_key=os.environ.get("ARGOS_DASHBOARD_VIEW_KEY", ""),
        dashboard_ssl=bool_env("ARGOS_DASHBOARD_SSL", False),
        dashboard_ssl_cert_path=os.environ.get(
            "ARGOS_DASHBOARD_SSL_CERT_PATH",
            "~/.config/argos/tls/dashboard.crt",
        ),
        dashboard_ssl_key_path=os.environ.get(
            "ARGOS_DASHBOARD_SSL_KEY_PATH",
            "~/.config/argos/tls/dashboard.key",
        ),
        dashboard_screensaver_seconds=float(os.environ.get("ARGOS_DASHBOARD_SCREENSAVER_SECONDS", "300")),
        dashboard_idle_url=os.environ.get("ARGOS_DASHBOARD_IDLE_URL", ""),
        dashboard_sp_notice_seconds=float(os.environ.get("ARGOS_DASHBOARD_SP_NOTICE_SECONDS", "8")),
        notice_speak_enabled=bool_env("ARGOS_NOTICE_SPEAK", True),
        notice_speak_max_chars=int(os.environ.get("ARGOS_NOTICE_SPEAK_MAX_CHARS", "60")),
        notice_speak_interval_seconds=float(os.environ.get("ARGOS_NOTICE_SPEAK_INTERVAL_SECONDS", "60")),
        notice_phrase_dir=os.environ.get("ARGOS_NOTICE_PHRASE_DIR", "~/.local/state/argos/notice-phrases"),
        android_notice_enabled=bool_env("ARGOS_NOTICE_ANDROID_ENABLED", False),
        android_notice_interval_seconds=float(os.environ.get("ARGOS_NOTICE_ANDROID_INTERVAL_SECONDS", "5")),
        android_notice_apps_json=os.environ.get("ARGOS_NOTICE_ANDROID_APPS_JSON", ""),
        android_notice_mute_json=os.environ.get("ARGOS_NOTICE_ANDROID_MUTE_JSON", ""),
        android_notice_summarize_min_chars=int(os.environ.get("ARGOS_NOTICE_ANDROID_SUMMARIZE_MIN_CHARS", "40")),
        android_notice_ollama_url=os.environ.get("ARGOS_NOTICE_ANDROID_OLLAMA_URL", ""),
        android_notice_ollama_model=os.environ.get("ARGOS_NOTICE_ANDROID_OLLAMA_MODEL", "gemma4:e4b"),
        android_notice_summary_timeout_seconds=float(
            os.environ.get("ARGOS_NOTICE_ANDROID_SUMMARY_TIMEOUT_SECONDS", "15")
        ),
        dashboard_default_font_size=os.environ.get("ARGOS_DASHBOARD_DEFAULT_FONT_SIZE", "medium"),
        dashboard_default_layout=_normalize_layout(os.environ.get("ARGOS_DASHBOARD_DEFAULT_LAYOUT", "standard")),
        dashboard_upload_dir=os.environ.get("ARGOS_DASHBOARD_UPLOAD_DIR", "/tmp/argos/uploads"),
        dashboard_upload_max_bytes=int(os.environ.get("ARGOS_DASHBOARD_UPLOAD_MAX_BYTES", str(5 * 1024 * 1024))),
        dashboard_upload_keep=int(os.environ.get("ARGOS_DASHBOARD_UPLOAD_KEEP", "50")),
        location_provider=os.environ.get("ARGOS_LOCATION_PROVIDER", "local"),
        remote_location_url=os.environ.get("ARGOS_REMOTE_LOCATION_URL", ""),
        remote_location_timeout_seconds=float(os.environ.get("ARGOS_REMOTE_LOCATION_TIMEOUT_SECONDS", "2")),
        remote_location_token=os.environ.get("ARGOS_REMOTE_LOCATION_TOKEN", ""),
        ptt_gpio=optional_int(os.environ.get("ARGOS_PTT_GPIO", os.environ.get("PI3_PTT_GPIO", ""))),
        ptt_bluetooth_mac=os.environ.get("ARGOS_PTT_BLUETOOTH_MAC", "").strip(),
        ptt_knob_device=os.environ.get("ARGOS_PTT_KNOB_DEVICE", "").strip(),
        ptt_devices=parse_profiles(os.environ.get("ARGOS_PTT_DEVICES_JSON", "[]")),
        ptt_double_click=_ptt_double_click_timing(),
        silence_rms_threshold=float(os.environ.get("SILENCE_RMS_THRESHOLD", "200")),
        dry_run=bool_env("DRY_RUN", False),
        codex_home=os.environ.get("ARGOS_CODEX_HOME", ""),
        codex_model=os.environ.get("ARGOS_CODEX_MODEL", ""),
        codex_sandbox=os.environ.get("ARGOS_CODEX_SANDBOX", "workspace-write"),
        codex_bypass_sandbox=bool_env("ARGOS_CODEX_BYPASS_SANDBOX", False),
        codex_approval_policy=os.environ.get("ARGOS_CODEX_APPROVAL", "on-request"),
        codex_extra_args=extra_args,
        antigravity_command=os.environ.get("ARGOS_ANTIGRAVITY_COMMAND", "agy"),
        antigravity_home=os.environ.get("ARGOS_ANTIGRAVITY_HOME", "~/.gemini/antigravity-cli"),
        antigravity_extra_args=antigravity_extra_args,
        claude_model=os.environ.get("ARGOS_CLAUDE_MODEL", ""),
        antigravity_model=os.environ.get("ARGOS_ANTIGRAVITY_MODEL", ""),
        antigravity_skip_permissions=bool_env("ARGOS_ANTIGRAVITY_SKIP_PERMISSIONS", True),
        antigravity_sandbox=bool_env("ARGOS_ANTIGRAVITY_SANDBOX", False),
        antigravity_print_timeout=os.environ.get("ARGOS_ANTIGRAVITY_PRINT_TIMEOUT", "5m0s"),
        antigravity_continue_session=bool_env("ARGOS_ANTIGRAVITY_CONTINUE_SESSION", False),
        antigravity_resume_saved=bool_env("ARGOS_ANTIGRAVITY_RESUME_SAVED", False),
        antigravity_prompt_prefix=os.environ.get(
            "ARGOS_ANTIGRAVITY_PROMPT_PREFIX",
            "",
        ),
        hermes_command=os.environ.get("ARGOS_HERMES_COMMAND", "hermes"),
        hermes_model=os.environ.get("ARGOS_HERMES_MODEL", ""),
        hermes_provider=os.environ.get("ARGOS_HERMES_PROVIDER", ""),
        hermes_toolsets=os.environ.get("ARGOS_HERMES_TOOLSETS", ""),
        hermes_skills=os.environ.get("ARGOS_HERMES_SKILLS", ""),
        hermes_source=os.environ.get("ARGOS_HERMES_SOURCE", "argos"),
        hermes_pass_session_id=bool_env("ARGOS_HERMES_PASS_SESSION_ID", True),
        hermes_resume_saved=bool_env("ARGOS_HERMES_RESUME_SAVED", True),
        hermes_extra_args=hermes_extra_args,
        tts_cache_enabled=bool_env("ARGOS_TTS_CACHE_ENABLED", True),
        tts_cache_max_chars=int(os.environ.get("ARGOS_TTS_CACHE_MAX_CHARS", "30")),
        tts_cache_max_size_mb=int(os.environ.get("ARGOS_TTS_CACHE_MAX_SIZE_MB", "200")),
        tts_cache_dir=os.environ.get("ARGOS_TTS_CACHE_DIR", "cache/tts"),
        agent_progress_voice=bool_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_VOICE", "ARGOS_CODEX_PROGRESS_VOICE", True
        ),
        agent_progress_first_delay_seconds=float_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_FIRST_DELAY_SECONDS", "ARGOS_CODEX_PROGRESS_FIRST_DELAY_SECONDS", 8.0
        ),
        agent_progress_interval_seconds=float_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_INTERVAL_SECONDS", "ARGOS_CODEX_PROGRESS_INTERVAL_SECONDS", 20.0
        ),
        agent_progress_start_phrases=split_phrases(
            "ARGOS_AGENT_PROGRESS_START_PHRASES", DEFAULT_AGENT_PROGRESS_START_PHRASES
        ),
        agent_progress_wait_phrases=split_phrases(
            "ARGOS_AGENT_PROGRESS_WAIT_PHRASES", DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
        ),
        agent_default_system_prompt=os.environ.get("ARGOS_AGENT_DEFAULT_SYSTEM_PROMPT", ""),
        codex_stream_mode=os.environ.get("ARGOS_CODEX_STREAM_MODE", "stream").strip().lower(),
        greeting_enabled=bool_env("ARGOS_GREETING_ENABLED", True),
        greeting_state_path=os.environ.get(
            "ARGOS_GREETING_STATE_PATH",
            "~/.local/state/argos/greeting-state.json",
        ),
        startup_splash_enabled=bool_env("ARGOS_STARTUP_SPLASH_ENABLED", True),
        startup_splash_seconds=float(os.environ.get("ARGOS_STARTUP_SPLASH_SECONDS", "3")),
        startup_sound_enabled=bool_env("ARGOS_STARTUP_SOUND_ENABLED", True),
        auth_enabled=bool_env("ARGOS_AUTH_ENABLED", False),
        auth_keyword_hash=os.environ.get("ARGOS_AUTH_KEYWORD_HASH", ""),
        auth_trust_seconds=int(os.environ.get("ARGOS_AUTH_TRUST_SECONDS", "1800")),
        auth_failure_threshold=int(os.environ.get("ARGOS_AUTH_FAILURE_THRESHOLD", "3")),
        auth_face_enabled=bool_env("ARGOS_AUTH_FACE_ENABLED", False),
        auth_face_samples_dir=os.environ.get("ARGOS_AUTH_FACE_SAMPLES_DIR", "~/.local/share/argos/face-auth"),
        auth_face_capture_command=os.environ.get(
            "ARGOS_AUTH_FACE_CAPTURE_COMMAND",
            "rpicam-still --nopreview --timeout 700 --width 640 --height 480 -o {path}",
        ),
        auth_face_capture_path=os.environ.get("ARGOS_AUTH_FACE_CAPTURE_PATH", "/tmp/argos/auth-face.jpg"),
        auth_face_image_rotation=int(os.environ.get("ARGOS_AUTH_FACE_IMAGE_ROTATION", "0")),
        auth_face_threshold=int(os.environ.get("ARGOS_AUTH_FACE_THRESHOLD", "68")),
        auth_face_min_matches=int(os.environ.get("ARGOS_AUTH_FACE_MIN_MATCHES", "1")),
        auth_face_detection_enabled=bool_env("ARGOS_AUTH_FACE_DETECTION_ENABLED", True),
        auth_face_min_detected_faces=int(os.environ.get("ARGOS_AUTH_FACE_MIN_DETECTED_FACES", "1")),
        auth_face_max_detected_faces=int(os.environ.get("ARGOS_AUTH_FACE_MAX_DETECTED_FACES", "1")),
        auth_face_detector_model_path=os.environ.get(
            "ARGOS_AUTH_FACE_DETECTOR_MODEL_PATH",
            "~/.local/share/argos/face-models/face_detection_yunet_2023mar.onnx",
        ),
        auth_face_recognizer_model_path=os.environ.get(
            "ARGOS_AUTH_FACE_RECOGNIZER_MODEL_PATH",
            "~/.local/share/argos/face-models/face_recognition_sface_2021dec.onnx",
        ),
        auth_face_sface_threshold=float(os.environ.get("ARGOS_AUTH_FACE_SFACE_THRESHOLD", "0.363")),
        auth_alert_command=os.environ.get("ARGOS_AUTH_ALERT_COMMAND", ""),
        auth_warning_sound_enabled=bool_env("ARGOS_AUTH_WARNING_SOUND_ENABLED", True),
        auth_warning_delay_seconds=float(os.environ.get("ARGOS_AUTH_WARNING_DELAY_SECONDS", "10")),
        auth_alert_delay_seconds=float(os.environ.get("ARGOS_AUTH_ALERT_DELAY_SECONDS", "30")),
        auth_warning_interval_seconds=float(os.environ.get("ARGOS_AUTH_WARNING_INTERVAL_SECONDS", "10")),
        kokoro_voice=os.environ.get("ARGOS_KOKORO_VOICE", "jf_alpha"),
        kokoro_speed=float(os.environ.get("ARGOS_KOKORO_SPEED", "1.0")),
        kokoro_repo_id=os.environ.get("ARGOS_KOKORO_REPO_ID", "hexgrad/Kokoro-82M"),
        kokoro_sample_rate=int(os.environ.get("ARGOS_KOKORO_SAMPLE_RATE", "24000")),
        whisper_model_size=os.environ.get("ARGOS_WHISPER_MODEL_SIZE", "small"),
        whisper_device=os.environ.get("ARGOS_WHISPER_DEVICE", "auto"),
        whisper_compute_type=os.environ.get("ARGOS_WHISPER_COMPUTE_TYPE", "int8"),
        voicevox_volume_scale=float(os.environ.get("VOICEVOX_VOLUME_SCALE", "1.0")),
        voicevox_bearer_token=os.environ.get("VOICEVOX_BEARER_TOKEN", ""),
        voicevox_accept_opus=bool_env("VOICEVOX_ACCEPT_OPUS", False),
        conversation_history_enabled=bool_env("ARGOS_CONVERSATION_HISTORY_ENABLED", False),
        conversation_history_path=os.environ.get(
            "ARGOS_CONVERSATION_HISTORY_PATH",
            "~/.local/state/argos/conversation-history.json",
        ),
        conversation_history_max_messages=int(
            os.environ.get("ARGOS_CONVERSATION_HISTORY_MAX_MESSAGES", "100")
        ),
        conversation_memory_enabled=bool_env("ARGOS_CONVERSATION_MEMORY_ENABLED", False),
        conversation_memory_path=os.environ.get(
            "ARGOS_CONVERSATION_MEMORY_PATH",
            "~/.local/state/argos/conversation-memory.json",
        ),
    )


def ensure_runtime_dirs() -> None:
    """ARGOS が使う実行時ディレクトリを作成する。"""
    Path("/tmp/argos").mkdir(parents=True, exist_ok=True)
