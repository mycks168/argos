"""設定から ARGOS の部品を作る関数群。

どれも設定だけを見て部品を1つ作る。部品どうしをつなぐのは ArgosApp の役目で、ここでは行わない。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path

from argos.config.agent_slot import runtime_slot_key
from argos.config.input_profiles import InputProfile, parse_profiles, product_id
from argos.config.ollama_endpoint import OllamaEndpoint
from argos.config.settings import Settings
from argos.hardware.audio import AudioPlayer
from argos.hardware.audio_input_stream import AudioInputStream
from argos.hardware.audio_priority import PriorityStreamWatcher, PriorityTiming
from argos.hardware.lcd import St7789TextDisplay
from argos.hardware.recording import Recorder, StreamRecorder
from argos.router.dynamic_choices import DynamicChoices
from argos.router.embedding_client import EmbeddingClient
from argos.router.fast_router import FastRouter
from argos.router.registry import ToolRegistry
from argos.router.tool_index import ToolIndex
from argos.router.vector_cache import VectorCache
from argos.services.agent.conversation_store import ConversationStore
from argos.services.audio.volume_state import AudioState
from argos.services.auth.access_gate import AuthGate
from argos.services.dashboard.server_config import (
    DashboardServerConfig,
    DashboardTlsConfig,
    DashboardView,
    LocationSource,
    UploadStore,
)
from argos.services.stt.ack_options import build_start_options
from argos.services.stt.gateway import SttGatewayClient
from argos.services.stt.stream import SttStreamClient
from argos.services.stt.stream_settings import StreamEndpoint, StreamOptions
from argos.services.stt.whisper import FasterWhisperClient
from argos.services.tts.cache import TTSCacheManager
from argos.services.tts.kokoro import KokoroClient
from argos.services.tts.voicevox import VoicevoxClient, VoicevoxVoice
from argos.services.wakeword.addressing import OllamaAddressingJudge
from argos.yaml_config import default_config_path, project_config

log = logging.getLogger(__name__)

UtteranceRecorder = Recorder | StreamRecorder

# ノブの古い設定（ptt.knob_device）を、製品別入力として扱うときのプリセット名。
LEGACY_KNOB_PRESET = "media_knob"


def uses_stt_stream(settings: Settings) -> bool:
    """stt-gateway の /stream で、録音しながら送る設定ならTrueを返す。"""
    return settings.stt.gateway_stream and bool(settings.stt.gateway_url.strip()) and not settings.dry_run


def audio_input_devices(settings: Settings) -> tuple[str, ...]:
    """録音に使う入力機器を、優先する順に返す。"""
    return tuple(settings.audio.input_devices) or (settings.audio.input_device,)


def build_audio_input_stream(settings: Settings, audio_devices: Iterable[str]) -> AudioInputStream | None:
    """ウェイクワード有効時にPTTと共有するマイク入力を作成する。

    stt-gateway へストリーミングで送るときも作る。録りながら音声を渡せるのは、
    共有マイク入力から録る StreamRecorder だけのため。このときは常時聞く処理が無いため、
    録音が終わって購読者がいなくなったらマイクを閉じる。
    """
    if settings.dry_run or not (settings.wakeword.enabled or uses_stt_stream(settings)):
        return None
    return AudioInputStream(
        audio_devices,
        settings.wakeword.capture_sample_rate,
        settings.audio.sample_rate,
        chunk_ms=settings.wakeword.chunk_ms,
        # ウェイクワードを使わないときは、PTTの録音中だけマイクを開く。
        stop_when_idle=not settings.wakeword.enabled,
    )


def build_recorder(
    settings: Settings, audio_devices: Iterable[str], input_stream: AudioInputStream | None
) -> UtteranceRecorder:
    """共有マイク入力があればそこから録り、なければ arecord で録る録音器を作る。"""
    if input_stream is not None:
        return StreamRecorder(input_stream, settings.audio.sample_rate)
    return Recorder(audio_devices, settings.audio.sample_rate)


def build_stt_gateway(settings: Settings) -> SttGatewayClient:
    """録り終えた音声を文字起こしする stt-gateway のクライアントを作る。"""
    stt = settings.stt
    return SttGatewayClient(
        stt.gateway_url, stt.language, stt.gateway_token, stt.gateway_use_opus, stt.gateway_opus_bitrate
    )


def build_stt_stream(settings: Settings) -> SttStreamClient | None:
    """録音しながら送り、相槌と最初の返事を受け取る /stream のクライアントを作る。"""
    if not uses_stt_stream(settings):
        return None
    stt = settings.stt
    return SttStreamClient(
        StreamEndpoint(stt.gateway_url, stt.gateway_token, stt.language),
        stt.gateway_opus_bitrate,
        StreamOptions(
            start_options=build_start_options(
                # 最初の返事は進捗音声の開始メッセージとして読み上げる。読み上げないなら作らせない。
                ack_enabled=settings.agent_progress.voice,
                backchannel_phrases=stt.gateway_backchannel_phrases,
                backchannel_min_interval_ms=stt.gateway_backchannel_min_interval_ms,
                backchannel_silence_ms=stt.gateway_backchannel_silence_ms,
            ),
            backchannel_start_delay_ms=stt.gateway_backchannel_start_delay_ms,
        ),
    )


# 索引作りの1回の問い合わせの待ち時間。モデルをメモリへ読み込む時間（10秒近く）を含む。
INDEX_TIMEOUT_SECONDS = 60.0
# 読み込み直しの間は発話を振り分けられないので、しばらく話しかけなくてもモデルをメモリに残す。
INDEX_KEEP_ALIVE = "24h"
TOOL_VECTORS_PATH = "~/.local/state/argos/router-vectors.npz"


def build_tool_registry(settings: Settings) -> ToolRegistry:
    """高速振り分けのツール置き場を作る。発話のたびに更新を確かめるので、ツールを足しても再起動は要らない。"""
    tool_dirs = tuple(Path(directory).expanduser() for directory in settings.router.tool_dirs)
    choices = DynamicChoices(project_config, runs_in_background=True)
    return ToolRegistry(tool_dirs or None, overrides=settings.extensions.overrides, choices=choices)


def build_fast_router(settings: Settings, registry: ToolRegistry) -> FastRouter | None:
    """高速振り分けが有効なら、ollama に問い合わせる振り分け器を作る。"""
    if not settings.router.enabled or settings.dry_run:
        return None
    endpoint = OllamaEndpoint(
        url=settings.router.url,
        model=settings.router.model,
        timeout_seconds=settings.router.timeout_seconds,
    )
    return FastRouter(registry, endpoint, build_tool_index(settings, registry))


def build_tool_index(settings: Settings, registry: ToolRegistry) -> ToolIndex:
    """ツールの候補を絞る索引を作る役を用意し、最初の発話に間に合うよう、索引作りを裏で始めておく。"""
    model = settings.router.embedding_model
    client = EmbeddingClient(OllamaEndpoint(settings.router.url, model, INDEX_TIMEOUT_SECONDS, INDEX_KEEP_ALIVE))
    index = ToolIndex(client, VectorCache(Path(TOOL_VECTORS_PATH).expanduser(), model), settings.router.candidate_limit)
    index.refresh(registry.tools())
    return index


def build_local_stt(settings: Settings) -> FasterWhisperClient:
    """stt-gateway が使えないときに使う、手元の Whisper を作る。"""
    whisper = settings.whisper
    return FasterWhisperClient(whisper.model_size, settings.stt.language, whisper.device, whisper.compute_type)


def build_voicevox(settings: Settings) -> VoicevoxClient:
    """VOICEVOX のクライアントを作る。"""
    voicevox = settings.voicevox
    voice = VoicevoxVoice(voicevox.speaker, voicevox.sample_rate, voicevox.speed_scale, voicevox.volume_scale)
    return VoicevoxClient(voicevox.url, voice, voicevox.bearer_token, voicevox.accept_opus)


def voicevox_speakers_by_slot_key(settings: Settings) -> dict[str, int]:
    """スロットごとに決めた VOICEVOX の話者を、スロットキーで引ける形にする。"""
    return {
        runtime_slot_key(slot.name, slot.provider): slot.voicevox_speaker
        for slot in settings.agent.slots
        if slot.voicevox_speaker is not None
    }


def build_kokoro(settings: Settings) -> KokoroClient:
    """Kokoro のクライアントを作る。"""
    kokoro = settings.kokoro
    return KokoroClient(kokoro.voice, kokoro.speed, kokoro.repo_id, kokoro.sample_rate)


def build_tts_cache(settings: Settings) -> TTSCacheManager:
    """合成した音声を使い回すキャッシュを作る。"""
    tts = settings.tts
    return TTSCacheManager(tts.cache_dir, tts.cache_max_chars, tts.cache_max_size_mb)


def build_audio_player(settings: Settings, saved: AudioState) -> AudioPlayer:
    """保存してある音量があればそれで、なければ設定の音量で再生器を作る。"""
    volume = saved.volume if saved.volume is not None else settings.audio.output_volume
    return AudioPlayer(settings.audio.output_device, settings.audio.output_card, volume)


def build_audio_priority(settings: Settings, audio: AudioPlayer) -> PriorityStreamWatcher | None:
    """ナビ(Waydroid)など他アプリの音声が鳴っている間、ARGOSの発話を保留する見張りを作る。"""
    if not settings.audio.yield_to_apps or settings.dry_run:
        return None
    audio.set_max_hold_seconds(settings.audio.yield_max_hold_seconds)
    return PriorityStreamWatcher(
        settings.audio.yield_to_apps,
        audio.hold,
        audio.release,
        timing=PriorityTiming(release_delay=settings.audio.yield_release_seconds),
    )


def build_lcd_display(settings: Settings) -> St7789TextDisplay | None:
    """設定に応じてLCD表示器を初期化する。初期化できなければ表示なしで続ける。"""
    if not settings.lcd.enabled:
        return None
    try:
        return St7789TextDisplay.create(settings.lcd)
    except Exception:
        log.exception("LCD表示を初期化できないため無効化します")
        return None


def build_conversation_store(settings: Settings) -> ConversationStore:
    """会話の履歴をファイルへ保存する置き場を作る。"""
    history = settings.conversation_history
    return ConversationStore(Path(history.path).expanduser(), history.enabled, history.max_messages)


def build_auth_gate(settings: Settings) -> AuthGate:
    """合言葉と信頼時間で本人確認を管理するゲートを作る。"""
    auth = settings.auth
    return AuthGate(auth.enabled, auth.keyword_hash, auth.trust_seconds, auth.failure_threshold)


def build_addressing_judge(settings: Settings) -> OllamaAddressingJudge | None:
    """呼びかけを意図で確かめる設定なら、ollama に問い合わせる判定器を作る。"""
    if settings.wakeword.verify != "intent":
        return None
    wakeword = settings.wakeword
    return OllamaAddressingJudge(
        url=wakeword.intent_ollama_url,
        model=wakeword.intent_model,
        timeout_seconds=wakeword.intent_timeout_seconds,
    )


def input_profiles_with_legacy_knob(settings: Settings) -> tuple[InputProfile, ...]:
    """製品別入力の一覧に、古い設定のノブを（まだ無ければ）加えて返す。"""
    profiles = tuple(settings.ptt.devices)
    if not settings.ptt.knob_device:
        return profiles
    legacy_id = product_id(settings.ptt.knob_device)
    if any(profile.id == legacy_id for profile in profiles):
        return profiles
    return profiles + parse_profiles(json.dumps([{"id": legacy_id, "preset": LEGACY_KNOB_PRESET}]))


def build_dashboard_server_config(settings: Settings) -> DashboardServerConfig:
    """設定から、HDMIダッシュボードサーバーの設定を作る。"""
    dashboard = settings.dashboard
    return DashboardServerConfig(
        host=dashboard.host,
        port=dashboard.port,
        token=dashboard.token,
        view=DashboardView(
            view_key=dashboard.view_key,
            screensaver_seconds=dashboard.screensaver_seconds,
            sp_notice_seconds=dashboard.sp_notice_seconds,
            default_font_size=dashboard.default_font_size,
            default_layout=dashboard.default_layout,
            idle_url=dashboard.idle_url,
        ),
        location=LocationSource(
            provider=settings.location_provider,
            remote_url=settings.remote_location.url,
            remote_timeout_seconds=settings.remote_location.timeout_seconds,
            remote_token=settings.remote_location.token,
        ),
        uploads=UploadStore(
            directory=Path(dashboard.upload_dir).expanduser(),
            max_bytes=dashboard.upload_max_bytes,
            keep=dashboard.upload_keep,
        ),
        camera_snapshot_path=Path(settings.camera_snapshot_path).expanduser(),
        config_path=default_config_path(),
        tls=DashboardTlsConfig(
            is_enabled=dashboard.ssl,
            certificate_path=Path(dashboard.ssl_cert_path),
            key_path=Path(dashboard.ssl_key_path),
        ),
    )
