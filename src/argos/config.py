"""ARGOS の設定読み込み。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from argos.yaml_config import apply_yaml_environment
from argos.agent_slot_options import slot_execution_mode, slot_tmux_timeout
from argos.config_groups import AcknowledgementSettings, AgentProgressSettings, AgentRunnerSettings, AgentSettings, AgentUsageSettings, AndroidNoticeSettings, AntigravitySettings, AudioSettings, AuthSettings, CodexSettings, ConversationHistorySettings, ConversationMemorySettings, DashboardSettings, ExtensionsSettings, GreetingSettings, HermesSettings, KokoroSettings, LcdSettings, NoticeSettings, PttSettings, RemoteLocationSettings, RouterSettings, StartupSettings, SttSettings, TtsSettings, VoicevoxSettings, WakewordSettings, WhisperSettings, group_from_flat
from argos.extensions import tool_overrides
from argos.hardware.button import DoubleClickTiming
from argos.hardware.input_profiles import InputProfile, parse_profiles
from argos.services.wakeword.verification import WakewordVerifyMode, parse_verify_mode

_PROCESS_ENVIRONMENT = set(os.environ)
apply_yaml_environment(None, _PROCESS_ENVIRONMENT)


# エージェント待機中に読み上げる進捗音声の既定フレーズ。
# provider共通。ARGOS_AGENT_PROGRESS_START_PHRASES などで上書きできる。
DEFAULT_AGENT_PROGRESS_START_PHRASES: tuple[str, ...] = (
    "わかった。少し待ってね。",
    "了解。やってみるね。",
    "確認するね。",
    "ちょっと待ってて。",
    "今見てみるね。",
    "すぐ調べるね。",
)
DEFAULT_AGENT_PROGRESS_WAIT_PHRASES: tuple[str, ...] = (
    "ちょっと時間かかってるけど、もう少し待ってね。",
    "もう少しだけ待ってね。まだ確認中だよ。",
    "まだ確認してる途中だよ。少し待ってね。",
    "時間かかってるけど、もうちょっと待ってね。",
)

# ウェイクワード経由STTの先頭に混ざる呼びかけの既定表記ゆれ。
# ARGOS_WAKEWORD_ALIASES（カンマ区切り）で上書きできる。
DEFAULT_WAKEWORD_ALIASES: tuple[str, ...] = (
    "アルゴス",
    "あるごす",
    "アルコス",
    "あるこす",
    "ARGOS",
    "Argos",
    "argos",
)


def _bool_env(name: str, default: bool) -> bool:
    """環境変数を真偽値として読み込む。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _env_with_fallback(name: str, fallback_name: str, default: str) -> str:
    """新しい環境変数名を優先し、なければ旧名、どちらもなければ既定値を返す。"""
    value = os.environ.get(name)
    if value is not None:
        return value
    return os.environ.get(fallback_name, default)


def _bool_env_with_fallback(name: str, fallback_name: str, default: bool) -> bool:
    """真偽値の環境変数を、新名優先・旧名フォールバックで読み込む。"""
    if os.environ.get(name) is not None:
        return _bool_env(name, default)
    return _bool_env(fallback_name, default)


def _ptt_double_click_timing() -> DoubleClickTiming:
    """PTTのダブルクリック判定時間を読み込む。未設定の項目は既定値にする。"""
    defaults = DoubleClickTiming()
    return DoubleClickTiming(
        max_press_seconds=float(
            os.environ.get("ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS", str(defaults.max_press_seconds))
        ),
        max_gap_seconds=float(os.environ.get("ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS", str(defaults.max_gap_seconds))),
    )


def _float_env_with_fallback(name: str, fallback_name: str, default: float) -> float:
    """浮動小数の環境変数を、新名優先・旧名フォールバックで読み込む。"""
    return float(_env_with_fallback(name, fallback_name, str(default)))


# 話している最中の相槌の文言。stt-gateway へ発話ごとに送り、ARGOS の起動時に合成しておく。
# VOICEVOX の 3 人の話者で聞き比べて決めた（2026-11-15）。「うんうん」は「う～ん」に、
# 「へえ」は上がって下がる抑揚が強く、「そうなんだ」は長くて抑揚が不自然に聞こえたため外した。
DEFAULT_STT_BACKCHANNEL_PHRASES = ("そっか", "なるほど", "うん")
# stt-gateway が受け付ける相槌の文言の上限（個数・1つの長さ）。超えると発話が始まらないため手前でそろえる。
STT_BACKCHANNEL_MAX_PHRASES = 10
STT_BACKCHANNEL_MAX_PHRASE_CHARS = 20


def _stt_backchannel_phrases() -> tuple[str, ...]:
    """相槌の文言を読み込み、stt-gateway が受け付ける個数と長さにそろえる。"""
    phrases = _split_phrases("STT_GATEWAY_BACKCHANNEL_PHRASES", DEFAULT_STT_BACKCHANNEL_PHRASES)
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


def _split_phrases(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """セミコロン（半角・全角）・改行区切りのフレーズ一覧を環境変数から読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return default
    phrases = tuple(part.strip() for part in re.split(r"[;；\n]+", raw) if part.strip())
    return phrases or default


def _split_aliases(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """カンマ（半角・全角）・改行区切りの別名一覧を環境変数から読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return default
    aliases = tuple(part.strip() for part in re.split(r"[,，、\n]+", raw) if part.strip())
    return aliases or default


def _normalize_layout(value: str) -> str:
    """ダッシュボードレイアウト名を正規化する ("standard" または "sp")。"""
    val = (value or "").strip().lower()
    if val in ("sp", "mobile"):
        return "sp"
    return "standard"



@dataclass(frozen=True)
class AgentSlot:
    """LLMエージェントの会話スロット設定。"""

    name: str
    provider: str
    cwd: str
    voicevox_speaker: int | None = None
    model: str = ""
    slot_type: str = "local"
    remote_url: str = ""
    remote_token: str = ""
    remote_name: str = ""
    remote_provider: str = ""
    ptt_cycle: bool = True
    command: str = ""
    extra_args: tuple[str, ...] = ()
    execution_mode: str = "cli"
    tmux_timeout_seconds: float = 1800.0


@dataclass(frozen=True)
class AgentUsageCommand:
    """LLMエージェント利用枠を取得する外部コマンド設定。"""

    provider: str
    command: str


@dataclass(frozen=True)
class Settings:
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
    acknowledgement_url: str = ""
    acknowledgement_token: str = ""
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
    router_timeout_seconds: float = 0.8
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
    wakeword_interval_seconds: float = 0.25
    wakeword_chunk_ms: int = 80
    wakeword_record_min_seconds: float = 1.0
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

    @property
    def voicevox(self) -> VoicevoxSettings:
        """VOICEVOX 読み上げの設定値をまとめて返す。"""
        return group_from_flat(VoicevoxSettings, self, "voicevox_")

    @property
    def kokoro(self) -> KokoroSettings:
        """Kokoro 読み上げの設定値をまとめて返す。"""
        return group_from_flat(KokoroSettings, self, "kokoro_")

    @property
    def whisper(self) -> WhisperSettings:
        """Whisper 文字起こしの設定値をまとめて返す。"""
        return group_from_flat(WhisperSettings, self, "whisper_")

    @property
    def tts(self) -> TtsSettings:
        """読み上げの分割・フィルター・キャッシュの設定値をまとめて返す。"""
        return group_from_flat(TtsSettings, self, "tts_")

    @property
    def notice(self) -> NoticeSettings:
        """通知の読み上げの設定値をまとめて返す。"""
        return group_from_flat(NoticeSettings, self, "notice_")

    @property
    def acknowledgement(self) -> AcknowledgementSettings:
        """相づち APIの設定値をまとめて返す。"""
        return group_from_flat(AcknowledgementSettings, self, "acknowledgement_")

    @property
    def audio(self) -> AudioSettings:
        """音声デバイスの設定値をまとめて返す。"""
        return group_from_flat(AudioSettings, self, "audio_")

    @property
    def ptt(self) -> PttSettings:
        """PTT 入力機器の設定値をまとめて返す。"""
        return group_from_flat(PttSettings, self, "ptt_")

    @property
    def stt(self) -> SttSettings:
        """音声認識ゲートウェイの設定値をまとめて返す。"""
        return group_from_flat(SttSettings, self, "stt_")

    @property
    def router(self) -> RouterSettings:
        """高速振り分けの設定値をまとめて返す。"""
        return group_from_flat(RouterSettings, self, "router_")

    @property
    def extensions(self) -> ExtensionsSettings:
        """個人拡張の設定値をまとめて返す。"""
        return group_from_flat(ExtensionsSettings, self, "extensions_")

    @property
    def dashboard(self) -> DashboardSettings:
        """HDMI ダッシュボードの設定値をまとめて返す。"""
        return group_from_flat(DashboardSettings, self, "dashboard_")

    @property
    def android_notice(self) -> AndroidNoticeSettings:
        """Android 通知の取り込みの設定値をまとめて返す。"""
        return group_from_flat(AndroidNoticeSettings, self, "android_notice_")

    @property
    def auth(self) -> AuthSettings:
        """合言葉と顔認証の設定値をまとめて返す。"""
        return group_from_flat(AuthSettings, self, "auth_")

    @property
    def wakeword(self) -> WakewordSettings:
        """ウェイクワードの設定値をまとめて返す。"""
        return group_from_flat(WakewordSettings, self, "wakeword_")

    @property
    def codex(self) -> CodexSettings:
        """Codex CLIの設定値をまとめて返す。"""
        return group_from_flat(CodexSettings, self, "codex_")

    @property
    def antigravity(self) -> AntigravitySettings:
        """Antigravity CLIの設定値をまとめて返す。"""
        return group_from_flat(AntigravitySettings, self, "antigravity_")

    @property
    def hermes(self) -> HermesSettings:
        """Hermes Agent CLIの設定値をまとめて返す。"""
        return group_from_flat(HermesSettings, self, "hermes_")

    @property
    def agent_runner(self) -> AgentRunnerSettings:
        """Agent Runnerの設定値をまとめて返す。"""
        return group_from_flat(AgentRunnerSettings, self, "agent_runner_")

    @property
    def agent_progress(self) -> AgentProgressSettings:
        """エージェントの進捗案内の設定値をまとめて返す。"""
        return group_from_flat(AgentProgressSettings, self, "agent_progress_")

    @property
    def agent_usage(self) -> AgentUsageSettings:
        """エージェントの利用量表示の設定値をまとめて返す。"""
        return group_from_flat(AgentUsageSettings, self, "agent_usage_")

    @property
    def conversation_history(self) -> ConversationHistorySettings:
        """会話履歴の設定値をまとめて返す。"""
        return group_from_flat(ConversationHistorySettings, self, "conversation_history_")

    @property
    def conversation_memory(self) -> ConversationMemorySettings:
        """会話の記憶の設定値をまとめて返す。"""
        return group_from_flat(ConversationMemorySettings, self, "conversation_memory_")

    @property
    def remote_location(self) -> RemoteLocationSettings:
        """リモートの現在地の設定値をまとめて返す。"""
        return group_from_flat(RemoteLocationSettings, self, "remote_location_")

    @property
    def agent(self) -> AgentSettings:
        """エージェントとスロットの設定値をまとめて返す。"""
        return group_from_flat(AgentSettings, self, "agent_")

    @property
    def lcd(self) -> LcdSettings:
        """LCD の設定値をまとめて返す。"""
        return group_from_flat(LcdSettings, self, "lcd_")

    @property
    def greeting(self) -> GreetingSettings:
        """起動時のあいさつの設定値をまとめて返す。"""
        return group_from_flat(GreetingSettings, self, "greeting_")

    @property
    def startup(self) -> StartupSettings:
        """起動時の画面と音の設定値をまとめて返す。"""
        return group_from_flat(StartupSettings, self, "startup_")


def resolve_agent_slot_model(settings: Settings, slot: AgentSlot) -> str:
    """スロット固有値を優先し、provider全体設定を後方互換の既定値として返す。"""
    if slot.model.strip():
        return slot.model.strip()
    provider = slot.provider.strip().lower()
    if provider == "codex":
        return settings.codex_model.strip()
    if provider in {"claude", "claudecode"}:
        return settings.claude_model.strip()
    if provider == "antigravity":
        return settings.antigravity_model.strip()
    if provider == "hermes":
        return settings.hermes_model.strip()
    return ""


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


def _load_agent_slots(default_provider: str) -> tuple[AgentSlot, ...]:
    """環境変数からLLMエージェント会話スロットを読み込む。"""
    unified = os.environ.get("ARGOS_AGENT_SLOTS_JSON", "").strip()
    if unified:
        return _parse_unified_agent_slots(unified, default_provider)

    slots: list[AgentSlot] = []
    default_cwd = os.environ.get("ARGOS_AGENT_CWD", os.environ.get("ARGOS_CODEX_CWD", "/opt/argos"))
    index = 1
    while True:
        raw = os.environ.get(f"ARGOS_AGENT_SLOT_{index}", "")
        if not raw:
            break
        parts = [part.strip() for part in raw.split(",", 4)]
        if parts and parts[0]:
            slots.append(
                AgentSlot(
                    name=parts[0],
                    provider=parts[1] if len(parts) > 1 and parts[1] else default_provider,
                    cwd=parts[2] if len(parts) > 2 and parts[2] else default_cwd,
                    voicevox_speaker=_optional_int(parts[3]) if len(parts) > 3 else None,
                    model=parts[4] if len(parts) > 4 else "",
                )
            )
        index += 1
    if slots:
        return tuple(slots)
    legacy_slots = _load_legacy_codex_slots(default_provider, default_cwd)
    if legacy_slots:
        return legacy_slots
    return (
        AgentSlot(
            name=os.environ.get("ARGOS_AGENT_SLOT_NAME", os.environ.get("ARGOS_CODEX_SLOT_NAME", "デフォルト")),
            provider=default_provider,
            cwd=default_cwd,
            voicevox_speaker=_optional_int(os.environ.get("ARGOS_AGENT_SLOT_VOICEVOX_SPEAKER")),
        ),
    )


def _parse_unified_agent_slots(raw: str, default_provider: str) -> tuple[AgentSlot, ...]:
    """YAMLから変換されたローカル・リモート共通スロットを読み込む。"""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("agent.slotsはYAMLの配列で指定してください") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError("agent.slotsには1件以上のスロットが必要です")

    default_cwd = os.environ.get("ARGOS_AGENT_CWD", os.environ.get("ARGOS_CODEX_CWD", "/opt/argos"))
    slots: list[AgentSlot] = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("agent.slotsの各要素はテーブルで指定してください")
        slot_type = str(item.get("type", "local")).strip().lower()
        name = str(item.get("name", "")).strip()
        if not name or slot_type not in {"local", "remote"}:
            raise ValueError("agent.slotsにはnameと有効なtypeが必要です")
        if slot_type == "remote":
            remote_url = str(item.get("url", "")).strip().rstrip("/")
            remote_name = str(item.get("remote_name", "")).strip()
            remote_provider = str(item.get("remote_provider", "")).strip()
            if not all((remote_url, remote_name, remote_provider)):
                raise ValueError("リモートスロットにはurl、remote_name、remote_providerが必要です")
            slots.append(
                AgentSlot(
                    name=name,
                    provider="remote",
                    cwd=remote_url,
                    voicevox_speaker=_optional_int(str(item.get("voicevox_speaker", ""))),
                    model=str(item.get("model", "")).strip(),
                    slot_type="remote",
                    remote_url=remote_url,
                    remote_token=str(item.get("token", "")).strip(),
                    remote_name=remote_name,
                    remote_provider=remote_provider,
                    ptt_cycle=bool(item.get("ptt_cycle", True)),
                )
            )
            continue
        slots.append(
            AgentSlot(
                name=name,
                provider=str(item.get("provider", default_provider)).strip() or default_provider,
                cwd=str(item.get("cwd", default_cwd)).strip() or default_cwd,
                voicevox_speaker=_optional_int(str(item.get("voicevox_speaker", ""))),
                model=str(item.get("model", "")).strip(),
                ptt_cycle=bool(item.get("ptt_cycle", True)),
                command=str(item.get("command", "")).strip(),
                extra_args=_slot_extra_args(item.get("extra_args", []), name),
                execution_mode=slot_execution_mode(item, name, default_provider),
                tmux_timeout_seconds=slot_tmux_timeout(item, name),
            )
        )
    return tuple(slots)


def _slot_extra_args(value: object, slot_name: str) -> tuple[str, ...]:
    """YAMLスロットの追加引数を文字列配列として検証する。"""
    if value in (None, []):
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"agent.slots[{slot_name}].extra_argsは文字列の配列で指定してください")
    return tuple(item for item in value if item)


def _load_legacy_codex_slots(default_provider: str, default_cwd: str) -> tuple[AgentSlot, ...]:
    """旧ARGOS_CODEX_SLOT形式を互換のため読み込む。"""
    slots: list[AgentSlot] = []
    index = 1
    while True:
        raw = os.environ.get(f"ARGOS_CODEX_SLOT_{index}", "")
        if not raw:
            break
        parts = [part.strip() for part in raw.split(",", 3)]
        if parts and parts[0]:
            slots.append(
                AgentSlot(
                    name=parts[0],
                    provider=default_provider,
                    cwd=parts[1] if len(parts) > 1 and parts[1] else default_cwd,
                )
            )
        index += 1
    return tuple(slots)


def _split_device_env(name: str) -> tuple[str, ...]:
    """環境変数を録音デバイス候補として読み込む。"""
    raw = os.environ.get(name, "")
    if not raw.strip():
        return ()
    if ";" in raw:
        return tuple(part.strip() for part in raw.split(";") if part.strip())
    import re

    devices = re.findall(r"(?:plug)?hw:CARD=[^,\s;]+,DEV=\d+|(?:sysdefault|front|dsnoop):CARD=[^,\s;]+(?:,DEV=\d+)?", raw)
    if devices:
        return tuple(devices)
    return (raw.strip(),)


def _optional_int(raw: str | None) -> int | None:
    """空文字をNoneとして扱い、値があれば整数へ変換する。"""
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())


def _load_agent_usage_commands() -> tuple[AgentUsageCommand, ...]:
    """環境変数からエージェント別の利用枠取得コマンドを読み込む。"""
    commands: list[AgentUsageCommand] = []
    prefix = "ARGOS_AGENT_USAGE_COMMAND_"
    for name, value in sorted(os.environ.items()):
        if not name.startswith(prefix) or not value.strip():
            continue
        provider = name[len(prefix) :].strip().lower()
        if provider and provider not in {"timeout_seconds"}:
            commands.append(AgentUsageCommand(provider=provider, command=value.strip()))
    return tuple(commands)


def _load_audio_input_devices() -> tuple[str, ...]:
    """互換の環境変数名から録音デバイス候補を読み込む。"""
    for name in ("AUDIO_INPUT_DEVICES", "ARGOS_AUDIO_INPUT_DEVICES", "ARGOS_INPUT_DEVICES", "ARGOS_INPUT_DEVICE"):
        devices = _split_device_env(name)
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
        agent_slots=_load_agent_slots(agent_provider),
        agent_system_prompt=os.environ.get("ARGOS_AGENT_SYSTEM_PROMPT", ""),
        agent_system_prompt_file=os.environ.get("ARGOS_AGENT_SYSTEM_PROMPT_FILE", ""),
        agent_system_prompt_state_path=os.environ.get(
            "ARGOS_AGENT_SYSTEM_PROMPT_STATE_PATH",
            "~/.argos/agent-system-prompts.json",
        ),
        agent_skills_dir=os.environ.get("ARGOS_AGENT_SKILLS_DIR", "/opt/argos/skills"),
        agent_usage_commands=_load_agent_usage_commands(),
        agent_usage_refresh_seconds=float(os.environ.get("ARGOS_AGENT_USAGE_REFRESH_SECONDS", "300")),
        agent_usage_command_timeout_seconds=float(
            os.environ.get(
                "ARGOS_AGENT_USAGE_TIMEOUT_SECONDS",
                os.environ.get("ARGOS_AGENT_USAGE_COMMAND_TIMEOUT_SECONDS", "5"),
            )
        ),
        wifi_status_refresh_seconds=float(os.environ.get("ARGOS_WIFI_STATUS_REFRESH_SECONDS", "10")),
        wakeword_enabled=_bool_env("ARGOS_WAKEWORD_ENABLED", False),
        listen_mode=os.environ.get("ARGOS_LISTEN_MODE", "wakeword").strip().lower(),
        wakeword_model_dir=os.environ.get("ARGOS_WAKEWORD_MODEL_DIR", "models/wakeword"),
        wakeword_embedding_hef=os.environ.get("ARGOS_WAKEWORD_EMBEDDING_HEF", ""),
        wakeword_threshold=float(os.environ.get("ARGOS_WAKEWORD_THRESHOLD", "0.5")),
        wakeword_capture_sample_rate=int(os.environ.get("ARGOS_WAKEWORD_CAPTURE_SAMPLE_RATE", "16000")),
        wakeword_interval_seconds=float(os.environ.get("ARGOS_WAKEWORD_INTERVAL_SECONDS", "0.25")),
        wakeword_chunk_ms=int(os.environ.get("ARGOS_WAKEWORD_CHUNK_MS", "80")),
        wakeword_record_min_seconds=float(os.environ.get("ARGOS_WAKEWORD_RECORD_MIN_SECONDS", "1.0")),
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
        wakeword_bargein_enabled=_bool_env("ARGOS_WAKEWORD_BARGEIN_ENABLED", False),
        wakeword_score_log_path=os.environ.get("ARGOS_WAKEWORD_SCORE_LOG_PATH", ""),
        wakeword_verify=parse_verify_mode(os.environ.get("ARGOS_WAKEWORD_VERIFY", "off")),
        wakeword_positive_capture=_bool_env("ARGOS_WAKEWORD_POSITIVE_CAPTURE", True),
        wakeword_intent_ollama_url=os.environ.get("ARGOS_WAKEWORD_INTENT_OLLAMA_URL", "").strip()
        or "http://localhost:11434",
        wakeword_intent_model=os.environ.get("ARGOS_WAKEWORD_INTENT_MODEL", "").strip() or "gemma4:e4b",
        wakeword_intent_timeout_seconds=float(os.environ.get("ARGOS_WAKEWORD_INTENT_TIMEOUT_SECONDS", "1.5")),
        wakeword_false_positive_capture=_bool_env("ARGOS_WAKEWORD_FALSE_POSITIVE_CAPTURE", True),
        wakeword_false_positive_dir=os.environ.get(
            "ARGOS_WAKEWORD_FALSE_POSITIVE_DIR", "/tmp/argos/wakeword-candidates"
        ),
        wakeword_aliases=_split_aliases("ARGOS_WAKEWORD_ALIASES", DEFAULT_WAKEWORD_ALIASES),
        camera_snapshot_path=os.environ.get("ARGOS_CAMERA_SNAPSHOT_PATH", "/tmp/argos/camera-latest.jpg"),
        stt_gateway_url=os.environ.get("STT_GATEWAY_URL", ""),
        stt_language=os.environ.get("STT_GATEWAY_LANGUAGE", "ja"),
        stt_gateway_token=os.environ.get("STT_GATEWAY_BEARER_TOKEN", ""),
        stt_gateway_use_opus=_bool_env("STT_GATEWAY_USE_OPUS", False),
        stt_gateway_opus_bitrate=os.environ.get("STT_GATEWAY_OPUS_BITRATE", "24k"),
        stt_gateway_stream=_bool_env("STT_GATEWAY_STREAM", False),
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
        router_enabled=_bool_env("ARGOS_ROUTER_ENABLED", False),
        router_mode=_router_mode(),
        router_url=os.environ.get("ARGOS_ROUTER_URL", "http://localhost:11434").strip() or "http://localhost:11434",
        router_model=os.environ.get("ARGOS_ROUTER_MODEL", "gemma4:e4b").strip() or "gemma4:e4b",
        router_timeout_seconds=min(5.0, max(0.1, float(os.environ.get("ARGOS_ROUTER_TIMEOUT_SECONDS", "0.8")))),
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
        audio_yield_to_apps=_split_aliases("AUDIO_YIELD_TO_APPS", ()),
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
        lcd_enabled=_bool_env("ARGOS_LCD_ENABLED", False),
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
        dashboard_enabled=_bool_env("ARGOS_DASHBOARD_ENABLED", False),
        dashboard_host=os.environ.get("ARGOS_DASHBOARD_HOST", "127.0.0.1"),
        dashboard_port=int(os.environ.get("ARGOS_DASHBOARD_PORT", "8765")),
        dashboard_token=os.environ.get("ARGOS_DASHBOARD_TOKEN", ""),
        dashboard_view_key=os.environ.get("ARGOS_DASHBOARD_VIEW_KEY", ""),
        dashboard_ssl=_bool_env("ARGOS_DASHBOARD_SSL", False),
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
        notice_speak_enabled=_bool_env("ARGOS_NOTICE_SPEAK", True),
        notice_speak_max_chars=int(os.environ.get("ARGOS_NOTICE_SPEAK_MAX_CHARS", "60")),
        notice_speak_interval_seconds=float(os.environ.get("ARGOS_NOTICE_SPEAK_INTERVAL_SECONDS", "60")),
        notice_phrase_dir=os.environ.get("ARGOS_NOTICE_PHRASE_DIR", "~/.local/state/argos/notice-phrases"),
        android_notice_enabled=_bool_env("ARGOS_NOTICE_ANDROID_ENABLED", False),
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
        ptt_gpio=_optional_int(os.environ.get("ARGOS_PTT_GPIO", os.environ.get("PI3_PTT_GPIO", ""))),
        ptt_bluetooth_mac=os.environ.get("ARGOS_PTT_BLUETOOTH_MAC", "").strip(),
        ptt_knob_device=os.environ.get("ARGOS_PTT_KNOB_DEVICE", "").strip(),
        ptt_devices=parse_profiles(os.environ.get("ARGOS_PTT_DEVICES_JSON", "[]")),
        ptt_double_click=_ptt_double_click_timing(),
        silence_rms_threshold=float(os.environ.get("SILENCE_RMS_THRESHOLD", "200")),
        dry_run=_bool_env("DRY_RUN", False),
        codex_home=os.environ.get("ARGOS_CODEX_HOME", ""),
        codex_model=os.environ.get("ARGOS_CODEX_MODEL", ""),
        codex_sandbox=os.environ.get("ARGOS_CODEX_SANDBOX", "workspace-write"),
        codex_bypass_sandbox=_bool_env("ARGOS_CODEX_BYPASS_SANDBOX", False),
        codex_approval_policy=os.environ.get("ARGOS_CODEX_APPROVAL", "on-request"),
        codex_extra_args=extra_args,
        antigravity_command=os.environ.get("ARGOS_ANTIGRAVITY_COMMAND", "agy"),
        antigravity_home=os.environ.get("ARGOS_ANTIGRAVITY_HOME", "~/.gemini/antigravity-cli"),
        antigravity_extra_args=antigravity_extra_args,
        claude_model=os.environ.get("ARGOS_CLAUDE_MODEL", ""),
        antigravity_model=os.environ.get("ARGOS_ANTIGRAVITY_MODEL", ""),
        antigravity_skip_permissions=_bool_env("ARGOS_ANTIGRAVITY_SKIP_PERMISSIONS", True),
        antigravity_sandbox=_bool_env("ARGOS_ANTIGRAVITY_SANDBOX", False),
        antigravity_print_timeout=os.environ.get("ARGOS_ANTIGRAVITY_PRINT_TIMEOUT", "5m0s"),
        antigravity_continue_session=_bool_env("ARGOS_ANTIGRAVITY_CONTINUE_SESSION", False),
        antigravity_resume_saved=_bool_env("ARGOS_ANTIGRAVITY_RESUME_SAVED", False),
        antigravity_prompt_prefix=os.environ.get(
            "ARGOS_ANTIGRAVITY_PROMPT_PREFIX",
            "",
        ),
        acknowledgement_url=os.environ.get("ARGOS_ACKNOWLEDGEMENT_URL", ""),
        acknowledgement_token=os.environ.get("ARGOS_ACKNOWLEDGEMENT_TOKEN", ""),
        hermes_command=os.environ.get("ARGOS_HERMES_COMMAND", "hermes"),
        hermes_model=os.environ.get("ARGOS_HERMES_MODEL", ""),
        hermes_provider=os.environ.get("ARGOS_HERMES_PROVIDER", ""),
        hermes_toolsets=os.environ.get("ARGOS_HERMES_TOOLSETS", ""),
        hermes_skills=os.environ.get("ARGOS_HERMES_SKILLS", ""),
        hermes_source=os.environ.get("ARGOS_HERMES_SOURCE", "argos"),
        hermes_pass_session_id=_bool_env("ARGOS_HERMES_PASS_SESSION_ID", True),
        hermes_resume_saved=_bool_env("ARGOS_HERMES_RESUME_SAVED", True),
        hermes_extra_args=hermes_extra_args,
        tts_cache_enabled=_bool_env("ARGOS_TTS_CACHE_ENABLED", True),
        tts_cache_max_chars=int(os.environ.get("ARGOS_TTS_CACHE_MAX_CHARS", "30")),
        tts_cache_max_size_mb=int(os.environ.get("ARGOS_TTS_CACHE_MAX_SIZE_MB", "200")),
        tts_cache_dir=os.environ.get("ARGOS_TTS_CACHE_DIR", "cache/tts"),
        agent_progress_voice=_bool_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_VOICE", "ARGOS_CODEX_PROGRESS_VOICE", True
        ),
        agent_progress_first_delay_seconds=_float_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_FIRST_DELAY_SECONDS", "ARGOS_CODEX_PROGRESS_FIRST_DELAY_SECONDS", 8.0
        ),
        agent_progress_interval_seconds=_float_env_with_fallback(
            "ARGOS_AGENT_PROGRESS_INTERVAL_SECONDS", "ARGOS_CODEX_PROGRESS_INTERVAL_SECONDS", 20.0
        ),
        agent_progress_start_phrases=_split_phrases(
            "ARGOS_AGENT_PROGRESS_START_PHRASES", DEFAULT_AGENT_PROGRESS_START_PHRASES
        ),
        agent_progress_wait_phrases=_split_phrases(
            "ARGOS_AGENT_PROGRESS_WAIT_PHRASES", DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
        ),
        agent_default_system_prompt=os.environ.get("ARGOS_AGENT_DEFAULT_SYSTEM_PROMPT", ""),
        codex_stream_mode=os.environ.get("ARGOS_CODEX_STREAM_MODE", "stream").strip().lower(),
        greeting_enabled=_bool_env("ARGOS_GREETING_ENABLED", True),
        greeting_state_path=os.environ.get(
            "ARGOS_GREETING_STATE_PATH",
            "~/.local/state/argos/greeting-state.json",
        ),
        startup_splash_enabled=_bool_env("ARGOS_STARTUP_SPLASH_ENABLED", True),
        startup_splash_seconds=float(os.environ.get("ARGOS_STARTUP_SPLASH_SECONDS", "3")),
        startup_sound_enabled=_bool_env("ARGOS_STARTUP_SOUND_ENABLED", True),
        auth_enabled=_bool_env("ARGOS_AUTH_ENABLED", False),
        auth_keyword_hash=os.environ.get("ARGOS_AUTH_KEYWORD_HASH", ""),
        auth_trust_seconds=int(os.environ.get("ARGOS_AUTH_TRUST_SECONDS", "1800")),
        auth_failure_threshold=int(os.environ.get("ARGOS_AUTH_FAILURE_THRESHOLD", "3")),
        auth_face_enabled=_bool_env("ARGOS_AUTH_FACE_ENABLED", False),
        auth_face_samples_dir=os.environ.get("ARGOS_AUTH_FACE_SAMPLES_DIR", "~/.local/share/argos/face-auth"),
        auth_face_capture_command=os.environ.get(
            "ARGOS_AUTH_FACE_CAPTURE_COMMAND",
            "rpicam-still --nopreview --timeout 700 --width 640 --height 480 -o {path}",
        ),
        auth_face_capture_path=os.environ.get("ARGOS_AUTH_FACE_CAPTURE_PATH", "/tmp/argos/auth-face.jpg"),
        auth_face_image_rotation=int(os.environ.get("ARGOS_AUTH_FACE_IMAGE_ROTATION", "0")),
        auth_face_threshold=int(os.environ.get("ARGOS_AUTH_FACE_THRESHOLD", "68")),
        auth_face_min_matches=int(os.environ.get("ARGOS_AUTH_FACE_MIN_MATCHES", "1")),
        auth_face_detection_enabled=_bool_env("ARGOS_AUTH_FACE_DETECTION_ENABLED", True),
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
        auth_warning_sound_enabled=_bool_env("ARGOS_AUTH_WARNING_SOUND_ENABLED", True),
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
        voicevox_accept_opus=_bool_env("VOICEVOX_ACCEPT_OPUS", False),
        conversation_history_enabled=_bool_env("ARGOS_CONVERSATION_HISTORY_ENABLED", False),
        conversation_history_path=os.environ.get(
            "ARGOS_CONVERSATION_HISTORY_PATH",
            "~/.local/state/argos/conversation-history.json",
        ),
        conversation_history_max_messages=int(
            os.environ.get("ARGOS_CONVERSATION_HISTORY_MAX_MESSAGES", "100")
        ),
        conversation_memory_enabled=_bool_env("ARGOS_CONVERSATION_MEMORY_ENABLED", False),
        conversation_memory_path=os.environ.get(
            "ARGOS_CONVERSATION_MEMORY_PATH",
            "~/.local/state/argos/conversation-memory.json",
        ),
    )


def ensure_runtime_dirs() -> None:
    """ARGOS が使う実行時ディレクトリを作成する。"""
    Path("/tmp/argos").mkdir(parents=True, exist_ok=True)
