"""分野ごとにまとめた設定値。

`Settings` の横並びの項目を、分野ごとの小さなクラスとして取り出すために使う。
段階的な整理の途中なので、値の元は今も `Settings` の各項目にある。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from argos.config.agent_slot import AgentSlot, AgentUsageCommand
    from argos.config.double_click import DoubleClickTiming
    from argos.config.input_profiles import InputProfile
    from argos.config.wakeword_verify import WakewordVerifyMode

T = TypeVar("T", bound="DataclassInstance")


def group_from_flat(group_type: type[T], source: object, prefix: str) -> T:
    """`source` の `接頭辞＋項目名` の値を集めて、分野のクラスを作る。"""
    return group_type(**{field.name: getattr(source, prefix + field.name) for field in fields(group_type)})


@dataclass(frozen=True)
class LcdSettings:
    """ST7789 LCD の設定値。"""

    enabled: bool
    width: int
    height: int
    x_offset: int
    y_offset: int
    dc_pin: str
    cs_pin: str
    reset_pin: str
    baudrate: int
    font_path: str
    font_size: int


@dataclass(frozen=True)
class GreetingSettings:
    """起動時のあいさつの設定値。"""

    enabled: bool
    state_path: str


@dataclass(frozen=True)
class StartupSettings:
    """起動時の画面と音の設定値。"""

    splash_enabled: bool
    splash_seconds: float
    sound_enabled: bool


@dataclass(frozen=True)
class VoicevoxSettings:
    """VOICEVOX 読み上げの設定値。"""

    url: str
    speaker: int
    sample_rate: int
    speed_scale: float
    volume_scale: float
    bearer_token: str
    accept_opus: bool


@dataclass(frozen=True)
class KokoroSettings:
    """Kokoro 読み上げの設定値。"""

    voice: str
    speed: float
    repo_id: str
    sample_rate: int


@dataclass(frozen=True)
class WhisperSettings:
    """Whisper 文字起こしの設定値。"""

    model_size: str
    device: str
    compute_type: str


@dataclass(frozen=True)
class TtsSettings:
    """読み上げの分割・フィルター・キャッシュの設定値。"""

    filter_url: str
    filter_token: str
    delimiters: str
    cache_enabled: bool
    cache_max_chars: int
    cache_max_size_mb: int
    cache_dir: str


@dataclass(frozen=True)
class NoticeSettings:
    """通知の読み上げの設定値。"""

    speak_enabled: bool
    speak_max_chars: int
    speak_interval_seconds: float
    phrase_dir: str


@dataclass(frozen=True)
class AudioSettings:
    """音声デバイスの設定値。"""

    input_device: str
    output_device: str
    output_card: str
    output_volume: int
    sample_rate: int
    input_devices: tuple[str, ...]
    state_path: str
    yield_to_apps: tuple[str, ...]
    yield_release_seconds: float
    yield_max_hold_seconds: float


@dataclass(frozen=True)
class PttSettings:
    """PTT 入力機器の設定値。"""

    gpio: int | None
    bluetooth_mac: str
    knob_device: str
    devices: tuple[InputProfile, ...]
    double_click: DoubleClickTiming


@dataclass(frozen=True)
class SttSettings:
    """音声認識ゲートウェイの設定値。"""

    gateway_url: str
    language: str
    gateway_token: str
    gateway_use_opus: bool
    gateway_opus_bitrate: str
    gateway_stream: bool
    gateway_backchannel_volume: float
    gateway_ack_timeout_seconds: float
    gateway_debug_recording_dir: str
    gateway_backchannel_min_interval_ms: int
    gateway_backchannel_phrases: tuple[str, ...]
    gateway_backchannel_skip_rate: float
    gateway_backchannel_start_delay_ms: int
    gateway_backchannel_silence_ms: int


@dataclass(frozen=True)
class RouterSettings:
    """高速振り分けの設定値。"""

    enabled: bool
    mode: str
    url: str
    model: str
    embedding_model: str
    candidate_limit: int
    timeout_seconds: float
    tool_dirs: tuple[str, ...]
    history_limit: int


@dataclass(frozen=True)
class ExtensionsSettings:
    """個人拡張の設定値。"""

    overrides: tuple[str, ...]


@dataclass(frozen=True)
class DashboardSettings:
    """HDMI ダッシュボードの設定値。"""

    enabled: bool
    host: str
    port: int
    token: str
    view_key: str
    ssl: bool
    ssl_cert_path: str
    ssl_key_path: str
    screensaver_seconds: float
    idle_url: str
    sp_notice_seconds: float
    default_font_size: str
    default_layout: str
    upload_dir: str
    upload_max_bytes: int
    upload_keep: int


@dataclass(frozen=True)
class AndroidNoticeSettings:
    """Android 通知の取り込みの設定値。"""

    enabled: bool
    interval_seconds: float
    apps_json: str
    mute_json: str
    summarize_min_chars: int
    ollama_url: str
    ollama_model: str
    summary_timeout_seconds: float


@dataclass(frozen=True)
class AuthSettings:
    """合言葉と顔認証の設定値。"""

    enabled: bool
    keyword_hash: str
    trust_seconds: int
    failure_threshold: int
    face_enabled: bool
    face_samples_dir: str
    face_capture_command: str
    face_capture_path: str
    face_image_rotation: int
    face_threshold: int
    face_min_matches: int
    face_detection_enabled: bool
    face_min_detected_faces: int
    face_max_detected_faces: int
    face_detector_model_path: str
    face_recognizer_model_path: str
    face_sface_threshold: float
    alert_command: str
    warning_sound_enabled: bool
    warning_delay_seconds: float
    alert_delay_seconds: float
    warning_interval_seconds: float


@dataclass(frozen=True)
class WakewordSettings:
    """ウェイクワードの設定値。"""

    enabled: bool
    model_dir: str
    embedding_hef: str
    threshold: float
    capture_sample_rate: int
    interval_seconds: float
    chunk_ms: int
    record_min_seconds: float
    listen_wait_seconds: float
    record_max_seconds: float
    record_silence_seconds: float
    pre_roll_seconds: float
    min_actual_seconds: float
    endpoint_mode: str
    vad_model_path: str
    vad_threshold: float
    vad_start_seconds: float
    vad_min_silence_seconds: float
    vad_check_seconds: float
    tts_cooldown_seconds: float
    followup_seconds: float
    bargein_enabled: bool
    score_log_path: str
    verify: WakewordVerifyMode
    positive_capture: bool
    intent_ollama_url: str
    intent_model: str
    intent_timeout_seconds: float
    false_positive_capture: bool
    false_positive_dir: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class CodexSettings:
    """Codex CLIの設定値。"""

    home: str
    model: str
    sandbox: str
    bypass_sandbox: bool
    approval_policy: str
    extra_args: tuple[str, ...]
    stream_mode: str


@dataclass(frozen=True)
class AntigravitySettings:
    """Antigravity CLIの設定値。"""

    command: str
    home: str
    extra_args: tuple[str, ...]
    model: str
    skip_permissions: bool
    sandbox: bool
    print_timeout: str
    continue_session: bool
    resume_saved: bool
    prompt_prefix: str


@dataclass(frozen=True)
class HermesSettings:
    """Hermes Agent CLIの設定値。"""

    command: str
    model: str
    provider: str
    toolsets: str
    skills: str
    source: str
    pass_session_id: bool
    resume_saved: bool
    extra_args: tuple[str, ...]


@dataclass(frozen=True)
class AgentRunnerSettings:
    """Agent Runnerの設定値。"""

    url: str
    token: str
    host: str
    port: int
    state_dir: str
    job_retention_days: float


@dataclass(frozen=True)
class AgentProgressSettings:
    """エージェントの進捗案内の設定値。"""

    voice: bool
    first_delay_seconds: float
    interval_seconds: float
    start_phrases: tuple[str, ...]
    wait_phrases: tuple[str, ...]


@dataclass(frozen=True)
class AgentUsageSettings:
    """エージェントの利用量表示の設定値。"""

    commands: tuple[AgentUsageCommand, ...]
    refresh_seconds: float
    command_timeout_seconds: float


@dataclass(frozen=True)
class ConversationHistorySettings:
    """会話履歴の設定値。"""

    enabled: bool
    path: str
    max_messages: int


@dataclass(frozen=True)
class ConversationMemorySettings:
    """会話の記憶の設定値。"""

    enabled: bool
    path: str


@dataclass(frozen=True)
class RemoteLocationSettings:
    """リモートの現在地の設定値。"""

    url: str
    timeout_seconds: float
    token: str


@dataclass(frozen=True)
class AgentSettings:
    """エージェントとスロットの設定値。"""

    provider: str
    state_path: str
    slots: tuple[AgentSlot, ...]
    default_system_prompt: str
    system_prompt: str
    system_prompt_file: str
    system_prompt_state_path: str
    skills_dir: str
