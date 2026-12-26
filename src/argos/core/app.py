"""ARGOS のメイン制御。"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import logging
import queue
import random
import signal
import tempfile
import threading
import time
import wave
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from argos.config.agent_slot import AgentSlot
from argos.config.defaults import (
    DEFAULT_AGENT_PROGRESS_START_PHRASES,
    DEFAULT_AGENT_PROGRESS_WAIT_PHRASES,
)
from argos.config.input_profiles import parse_profiles, product_id
from argos.config.ollama_endpoint import OllamaEndpoint
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.core.android_notice_watcher import (
    AndroidNotice,
    AndroidNoticeWatcher,
    NoticePolling,
    NoticeSelection,
    NoticeSummary,
)
from argos.core.auth_coordinator import AuthChecks, AuthCoordinator, AuthOutputs
from argos.core.backchannel_player import BackchannelPlayer, BackchannelVoice
from argos.core.notice_speaker import (
    BUSY_STATUS_CODES,
    CONVERSATION_STATUS_CODES,
    NoticeGate,
    NoticePolicy,
    NoticeSpeaker,
    NoticeVoice,
)
from argos.core.periodic_monitor import PeriodicMonitor
from argos.core.slot_announcer import SlotAnnouncer
from argos.core.speech_controller import SpeechController, SpeechOutputs
from argos.core.speech_route import SpeechRoute, TerminalNoticeHub
from argos.core.speech_synthesis import SlotVoices, SpeechSynthesizer, TtsEngines
from argos.core.status_controller import StatusController
from argos.core.terminal_stream_turn import (
    TerminalStreamPorts,
    TerminalStreamTurn,
    TurnEvent,
)
from argos.core.terminal_turn_ids import TerminalTurnIds
from argos.hardware.audio import AudioPlayer
from argos.hardware.audio_input_stream import AudioInputStream
from argos.hardware.audio_priority import PriorityStreamWatcher, PriorityTiming
from argos.hardware.bluetooth_media import BluetoothMediaInput, MediaButtonHandlers
from argos.hardware.button import ButtonPtt, PttHandlers
from argos.hardware.gpio import GpioPttInput
from argos.hardware.input_profiles import ProfileInput, matches_device
from argos.hardware.lcd import St7789TextDisplay
from argos.hardware.recording import (
    STT_LEADING_SILENCE_SECONDS,
    Recorder,
    StreamRecorder,
    check_audio_level,
    cleanup_stale_recordings,
)
from argos.router.fast_router import FastRouter
from argos.router.registry import ToolRegistry
from argos.router.tool_spec import ToolError
from argos.services.acknowledgement.selector import AcknowledgementSelector
from argos.services.agent import create_agent_client
from argos.services.agent.background.text import background_text
from argos.services.agent.console.protocol import (
    ConsoleCommand,
    ConsoleResponse,
    ObservedTerminalInput,
    split_terminal_input,
)
from argos.services.agent.conversation_store import ConversationStore
from argos.services.agent.runner.client import RunnerSlotBusyError
from argos.services.agent.usage import AgentUsageProvider
from argos.services.android_notice.rules import parse_apps, parse_mute_rules
from argos.services.android_notice.summarizer import OllamaSummarizer
from argos.services.audio.volume_state import AudioStateStore
from argos.services.auth.access_gate import AuthGate
from argos.services.auth.face_auth import FaceAuthVerifier
from argos.services.auth.security_alert import SecurityAlertDispatcher
from argos.services.bluetooth.chime import (
    BluetoothConnectionChime,
    build_bluetooth_chime,
)
from argos.services.bluetooth.devices import read_connected_bluetooth_types
from argos.services.dashboard.dashboard_models import NotificationSpeech
from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
    DashboardTlsConfig,
    DashboardView,
    LocationSource,
    UploadStore,
)
from argos.services.dashboard.state import DashboardState
from argos.services.greeting import GreetingManager
from argos.services.network import read_wifi_status
from argos.services.notice_speech import PhraseStore
from argos.services.startup import build_alarm_sound, build_startup_chime
from argos.services.stt.ack_options import build_start_options
from argos.services.stt.debug_recording import save_debug_recording
from argos.services.stt.gateway import SttGatewayClient
from argos.services.stt.stream import SttStreamClient, SttStreamUtterance
from argos.services.stt.stream_settings import StreamEndpoint, StreamOptions
from argos.services.stt.whisper import FasterWhisperClient
from argos.services.tts.cache import TTSCacheManager
from argos.services.tts.filter import TtsFilterClient
from argos.services.tts.kokoro import KokoroClient
from argos.services.tts.voicevox import VoicevoxClient, VoicevoxVoice
from argos.services.wakeword import (
    WakeWordListener,
    save_false_positive_candidate,
    save_positive_candidate,
)
from argos.services.wakeword.addressing import (
    OllamaAddressingJudge,
    last_conversation_turn,
)
from argos.services.wakeword.listener_settings import (
    SAMPLE_RATE as WAKEWORD_SAMPLE_RATE,
)
from argos.services.wakeword.listener_settings import (
    SpeechEndpoint,
    UtteranceRecording,
    WakeWordCallbacks,
    WakeWordDetection,
    WakeWordInput,
)
from argos.services.wakeword.verification import (
    RejectedUtterance,
    check_wakeword_utterance,
)
from argos.yaml_config import default_config_path

log = logging.getLogger(__name__)


# 旧名の後方互換エイリアス。既定フレーズは config 側に集約した。
CODEX_PROGRESS_START_PHRASES = DEFAULT_AGENT_PROGRESS_START_PHRASES
CODEX_PROGRESS_WAIT_PHRASES = DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
TERMINAL_PROGRESS_AUDIO_ASSET_LIMIT = 64


@dataclass
class TerminalAgentStreamState:
    """別スレッドで読む端末応答と、配信確認待ちのRunnerジョブを保持する。"""

    events: queue.Queue[str | Exception | None]
    completed_job_id: str = ""

    def record_completion(self, job_id: str) -> None:
        """SSE送信後に配信確認するRunnerジョブIDを記録する。"""
        self.completed_job_id = job_id


class RunnerDeliveryAcknowledger(Protocol):
    """Runnerジョブの配信完了を通知できるクライアント。"""

    def mark_delivered(self, job_id: str) -> None:
        """指定したRunnerジョブを配信済みにする。"""


def _select_progress_start_phrase(
    user_text: str,
    acknowledgement: AcknowledgementSelector | None,
    phrases: tuple[str, ...],
) -> str:
    """発話内容を考慮して処理開始時の短い案内文を選ぶ。"""
    candidates = phrases or DEFAULT_AGENT_PROGRESS_START_PHRASES
    if acknowledgement is not None and user_text:
        return acknowledgement.select_phrase(user_text, candidates)
    return random.choice(candidates)


def _select_progress_wait_phrase(phrases: tuple[str, ...]) -> str:
    """長時間処理中に使う短い案内文を候補から選ぶ。"""
    return random.choice(phrases or DEFAULT_AGENT_PROGRESS_WAIT_PHRASES)


# 最初の返事（stt-gateway の ack）を読み上げたときに、エージェントへの依頼の末尾に付ける補足。
# 付けないと、本回答が「うん、〜なんだね」と同じ受け止めを繰り返し、返事が 2 回続いて不自然になる。
# 返事の言葉そのものは書かない。書くと、エージェントがその言葉の良し悪しを語り始めることがあった
# （今日の発話 7 件を Codex で比べた結果。docs/basic_design.md の「最初の返事」）。
FIRST_REPLY_AGENT_HINT = (
    "（音声会話の補足：あなたの回答の前に、ARGOSがすでに短い返事をしています。"
    "回答は受け止めや相槌の言葉から始めず、本題から話してください。）"
)


def _relative_time(then: datetime.datetime, now: datetime.datetime) -> str:
    """何分前・何時間前かを、短い日本語で返す。"""
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "1分以内"
    if minutes < 60:
        return f"{minutes}分前"
    hours = minutes // 60
    return f"{hours}時間前" if hours < 48 else f"{hours // 24}日前"


def _format_local_turns(turns: list[tuple[datetime.datetime, str, str]], now: datetime.datetime) -> str:
    """エージェントが知らない、ARGOSだけで済ませた会話を、時刻付きの会話履歴として書く。"""
    lines = [
        f"- {then.month}月{then.day}日 {then.hour}:{then.minute:02d}（{_relative_time(then, now)}） "
        f"利用者「{user}」 ARGOS「{reply}」"
        for then, user, reply in turns
    ]
    return "（前の会話：\n" + "\n".join(lines) + "\n）\n"


def _prompt_after_first_reply(text: str) -> str:
    """最初の返事を読み上げた後にエージェントへ渡す依頼を作る。"""
    return f"{text}\n\n{FIRST_REPLY_AGENT_HINT}"


class AgentProgressAnnouncer:
    """LLMエージェント待機中の進捗音声を管理する。"""

    def __init__(
        self,
        speak_status,
        first_delay_seconds: float,
        interval_seconds: float,
        user_text: str = "",
        acknowledgement: AcknowledgementSelector | None = None,
        start_phrases: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_START_PHRASES,
        wait_phrases: tuple[str, ...] = DEFAULT_AGENT_PROGRESS_WAIT_PHRASES,
        first_reply: Callable[[], str | None] | None = None,
    ) -> None:
        """読み上げ関数と通知間隔、進捗フレーズを初期化する。

        first_reply を渡すと、開始メッセージにその戻り値（stt-gateway が作った最初の返事）を使う。
        None や空文字が返ったときは、従来どおり候補から選ぶ。
        """
        self._speak_status = speak_status
        self._first_delay_seconds = first_delay_seconds
        self._interval_seconds = interval_seconds
        self._user_text = user_text
        self._acknowledgement = acknowledgement
        self._start_phrases = start_phrases or DEFAULT_AGENT_PROGRESS_START_PHRASES
        self._wait_phrases = wait_phrases or DEFAULT_AGENT_PROGRESS_WAIT_PHRASES
        self._first_reply = first_reply
        # 開始メッセージに最初の返事を使ったか。使ったときは、エージェントへ補足を付ける。
        self.used_first_reply = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """開始メッセージを読み上げ、待機通知スレッドを起動する。"""
        phrase = self._take_first_reply()
        self.used_first_reply = bool(phrase)
        if not phrase:
            phrase = _select_progress_start_phrase(
                self._user_text,
                self._acknowledgement,
                self._start_phrases,
            )
        self._speak_status(phrase)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _take_first_reply(self) -> str:
        """最初の返事を取り出す。取り出せなければ空文字を返す。"""
        if self._first_reply is None:
            return ""
        try:
            return (self._first_reply() or "").strip()
        except Exception:
            log.exception("最初の返事を取得できませんでした")
            return ""

    def stop(self) -> None:
        """待機通知を停止する。"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _run(self) -> None:
        """一定時間ごとに待機中メッセージを読み上げる。"""
        if self._stop.wait(self._first_delay_seconds):
            return
        while not self._stop.is_set():
            self._speak_random(self._wait_phrases)
            if self._stop.wait(self._interval_seconds):
                return

    def _speak_random(self, phrases: tuple[str, ...]) -> None:
        """候補からランダムに1つ読み上げる。"""
        self._speak_status(_select_progress_wait_phrase(phrases))


# 旧名の後方互換エイリアス。
CodexProgressAnnouncer = AgentProgressAnnouncer


class ArgosApp:
    """PTT 録音からLLMエージェント応答の読み上げまでを束ねる。"""

    def __init__(self, settings: Settings) -> None:
        """各サービスクライアントと状態機械を初期化する。"""
        self._settings = settings
        cleanup_stale_recordings()
        audio_devices = settings.audio.input_devices or (settings.audio.input_device,)
        self._audio_input_stream = self._create_audio_input_stream(settings, audio_devices)
        if self._audio_input_stream is not None:
            self._recorder = StreamRecorder(self._audio_input_stream, settings.audio.sample_rate)
        else:
            self._recorder = Recorder(audio_devices, settings.audio.sample_rate)
        self._stt = SttGatewayClient(
            settings.stt.gateway_url,
            settings.stt.language,
            settings.stt.gateway_token,
            settings.stt.gateway_use_opus,
            settings.stt.gateway_opus_bitrate,
        )
        # stt-gateway の /stream。録音しながら送り、相槌と最初の返事を受け取る。
        self._stt_stream = (
            SttStreamClient(
                StreamEndpoint(settings.stt.gateway_url, settings.stt.gateway_token, settings.stt.language),
                settings.stt.gateway_opus_bitrate,
                StreamOptions(
                    start_options=build_start_options(
                        # 最初の返事は進捗音声の開始メッセージとして読み上げる。読み上げないなら作らせない。
                        ack_enabled=settings.agent_progress.voice,
                        backchannel_phrases=settings.stt.gateway_backchannel_phrases,
                        backchannel_min_interval_ms=settings.stt.gateway_backchannel_min_interval_ms,
                        backchannel_silence_ms=settings.stt.gateway_backchannel_silence_ms,
                    ),
                    backchannel_start_delay_ms=settings.stt.gateway_backchannel_start_delay_ms,
                ),
            )
            if _uses_stt_stream(settings)
            else None
        )
        self._utterance_stream: SttStreamUtterance | None = None
        self._utterance_stream_lock = threading.Lock()
        # 高速振り分け。ツール置き場は発話のたびに更新を確かめるので、ツールを足しても再起動は要らない。
        self._tool_registry = ToolRegistry(
            tuple(Path(d).expanduser() for d in settings.router.tool_dirs) if settings.router.tool_dirs else None,
            overrides=settings.extensions.overrides,
        )
        self._fast_router: FastRouter | None = (
            FastRouter(
                self._tool_registry,
                OllamaEndpoint(
                    url=settings.router.url,
                    model=settings.router.model,
                    timeout_seconds=settings.router.timeout_seconds,
                ),
            )
            if settings.router.enabled and not settings.dry_run
            else None
        )
        # ARGOSだけで済ませた会話（時刻, 発話, 返事）。次にエージェントへ頼むとき、会話履歴として付ける。
        self._local_turns: list[tuple[datetime.datetime, str, str]] = []
        self._local_turns_lock = threading.Lock()
        self._local_stt = FasterWhisperClient(
            settings.whisper.model_size,
            settings.stt.language,
            settings.whisper.device,
            settings.whisper.compute_type,
        )
        self._agent = create_agent_client(settings)
        self._agent_usage = AgentUsageProvider(
            settings.agent_usage.commands,
            settings.agent_usage.command_timeout_seconds,
        )
        self._tts_filter = TtsFilterClient(settings.tts.filter_url, settings.tts.filter_token)
        self._acknowledgement = AcknowledgementSelector()
        self._voicevox = VoicevoxClient(
            settings.voicevox.url,
            VoicevoxVoice(
                settings.voicevox.speaker,
                settings.voicevox.sample_rate,
                settings.voicevox.speed_scale,
                settings.voicevox.volume_scale,
            ),
            settings.voicevox.bearer_token,
            settings.voicevox.accept_opus,
        )
        self._voicevox_speakers_by_slot_key = {
            _app_slot_key(slot.name, slot.provider): slot.voicevox_speaker
            for slot in settings.agent.slots
            if slot.voicevox_speaker is not None
        }
        self._kokoro = KokoroClient(
            settings.kokoro.voice,
            settings.kokoro.speed,
            settings.kokoro.repo_id,
            settings.kokoro.sample_rate,
        )
        self._tts_cache = TTSCacheManager(
            settings.tts.cache_dir,
            settings.tts.cache_max_chars,
            settings.tts.cache_max_size_mb,
        )
        self._audio_state = AudioStateStore(settings.audio.state_path)
        saved_audio_state = self._audio_state.load()
        initial_volume = saved_audio_state.volume if saved_audio_state.volume is not None else settings.audio.output_volume
        self._audio = AudioPlayer(settings.audio.output_device, settings.audio.output_card, initial_volume)
        # ナビ(Waydroid)など他アプリの音声が鳴っている間は、ARGOSの発話を保留して重ならないようにする。
        self._audio_priority: PriorityStreamWatcher | None = None
        if settings.audio.yield_to_apps and not settings.dry_run:
            self._audio.set_max_hold_seconds(settings.audio.yield_max_hold_seconds)
            self._audio_priority = PriorityStreamWatcher(
                settings.audio.yield_to_apps,
                self._audio.hold,
                self._audio.release,
                timing=PriorityTiming(release_delay=settings.audio.yield_release_seconds),
            )
        self._lcd = self._create_lcd_display(settings)
        self._dashboard_state = DashboardState(max_messages=settings.conversation_history.max_messages)
        self._conversation_store = ConversationStore(
            Path(settings.conversation_history.path).expanduser(),
            settings.conversation_history.enabled,
            settings.conversation_history.max_messages,
        )
        self._dashboard_state.set_audio_volume(self._audio.volume)
        self._dashboard_state.set_conversation_memory_enabled(settings.conversation_memory.enabled)
        self._dashboard_state.set_slots(
            [(slot.name, slot.provider, resolve_agent_slot_model(settings, slot)) for slot in settings.agent.slots]
        )
        self._dashboard_state.restore_histories(self._conversation_store.load_histories())
        self._terminal_progress_audio_assets: OrderedDict[str, bytes] = OrderedDict()
        self._terminal_progress_audio_lock = threading.Lock()
        # 端末の発話のうち、エージェントへ渡したもの。送り直しで二重に渡さないため。
        self._terminal_turn_ids = TerminalTurnIds()
        self._sync_agent_display()
        self._dashboard_server = self._create_dashboard_server(settings)
        self._greeting = GreetingManager(settings.greeting.state_path) if settings.greeting.enabled else None
        self._auth = AuthGate(
            settings.auth.enabled,
            settings.auth.keyword_hash,
            settings.auth.trust_seconds,
            settings.auth.failure_threshold,
        )
        self._face_auth = FaceAuthVerifier.from_settings(settings.auth)
        self._security_alert = SecurityAlertDispatcher(settings.auth.alert_command)
        self._button = ButtonPtt(
            PttHandlers(
                on_press=self._on_ptt_press,
                on_release=self._on_ptt_release,
                on_double_click=self._on_double_click,
                on_cancel=self._on_cancel,
            ),
            should_record_short_press=self._is_auth_locked,
            timing=settings.ptt.double_click,
        )
        self._bluetooth_button = ButtonPtt(
            PttHandlers(
                on_press=self._on_ptt_press,
                on_release=self._on_ptt_release,
                on_double_click=self._on_double_click,
                on_cancel=self._on_cancel,
            ),
            should_record_short_press=self._is_auth_locked,
            timing=settings.ptt.double_click,
        )
        self._shutdown = threading.Event()
        self._restart_requested = False
        # 再起動を求められてから止まるまでの秒数。ダッシュボードへ応答を返す時間を残す。
        self._restart_delay_seconds = 0.5
        self._status = StatusController(self._dashboard_state, self._auth.is_authenticated)
        initial_muted = saved_audio_state.muted if saved_audio_state.muted is not None else False
        synthesizer = SpeechSynthesizer(
            settings,
            TtsEngines(self._tts_filter, self._voicevox, self._kokoro, self._tts_cache),
            SlotVoices(
                self._voicevox_speakers_by_slot_key,
                settings.voicevox.speaker,
                lambda: _app_slot_key(self._agent.current_name, self._agent.current_provider),
            ),
            self._report_error,
        )
        self._speech = SpeechController(
            settings,
            synthesizer,
            SpeechOutputs(self._audio, self._lcd, self._dashboard_state, self._status, self._report_error),
            self._is_current_slot_key,
            self._shutdown,
        )
        self._speech.set_muted(initial_muted)
        self._slot_announcer = SlotAnnouncer(self._announce_slot_switch)
        self._backchannel = BackchannelPlayer(
            voice=BackchannelVoice(
                synthesize=self._speech.synthesize_for_notice,
                play=self._audio.play_wav,
                speaker=self._speech.current_speaker_id,
            ),
            can_play=self._can_play_backchannel,
            volume=settings.stt.gateway_backchannel_volume,
            skip_rate=settings.stt.gateway_backchannel_skip_rate,
        )
        # 自分から鳴らす音（通知・後から届いた応答）は、最後に音声で操作された端末の1か所で鳴らす。
        self._speech_route = SpeechRoute()
        self._terminal_notices = TerminalNoticeHub()
        # 通知を声でも知らせる。運転中など、画面を見られないときに、気づけるようにする。
        self._notice_speaker = NoticeSpeaker(
            enabled=settings.notice.speak_enabled and not settings.dry_run,
            voice=NoticeVoice(
                synthesize=self._speech.synthesize_for_notice,
                play=self._play_notice,
                store=PhraseStore(Path(settings.notice.phrase_dir).expanduser()),
                speakers=self._speech.known_speaker_ids,
                current_speaker=self._speech.current_speaker_id,
            ),
            gate=NoticeGate(
                is_muted=self._speech.is_muted,
                is_busy=self._is_speech_busy,
                is_locked=self._is_auth_locked,
                is_conversation_active=self._is_conversation_active,
                is_completion_pending=self._is_completion_pending,
            ),
            policy=NoticePolicy(
                max_chars=settings.notice.speak_max_chars,
                min_interval=settings.notice.speak_interval_seconds,
            ),
        )
        self._dashboard_state.add_notification_listener(self._notice_speaker.submit)
        self._android_notice = _build_android_notice_watcher(settings, self._post_android_notice)
        self._auth_coord = AuthCoordinator(
            settings=settings,
            checks=AuthChecks(auth=self._auth, face_auth=self._face_auth, security_alert=self._security_alert),
            outputs=AuthOutputs(
                status=self._status,
                dashboard_state=self._dashboard_state,
                speak_status=lambda text: self._speech.speak_status(text),
                audio=self._audio,
                report_error=self._report_error,
            ),
            is_recording=lambda: self._recorder.is_recording,
            shutdown=self._shutdown,
        )
        self._microphone_enabled = True
        self._pending_slot_speech: dict[str, str] = {}
        self._pending_speech_thread: threading.Thread | None = None
        self._agent_delivery_thread: threading.Thread | None = None
        self._agent_usage_monitor: PeriodicMonitor | None = None
        self._wifi_status_monitor: PeriodicMonitor | None = None
        self._bluetooth_status_monitor: PeriodicMonitor | None = None
        self._worker: threading.Thread | None = None
        self._wakeword_listener: WakeWordListener | None = None
        self._wakeword_recording = threading.Event()
        self._wakeword_ptt_hold = threading.Event()
        # 呼びかけを文字起こしで確かめるまでの間。誤検知で相槌を鳴らさないよう、この間は鳴らさない。
        self._wakeword_awaiting_verification = threading.Event()
        # ウェイクワードの録音中にPTTが押されたか。押したなら話す意思がはっきりしているので確かめない。
        self._wakeword_confirmed_by_ptt = threading.Event()
        self._addressing_judge = (
            OllamaAddressingJudge(
                url=settings.wakeword.intent_ollama_url,
                model=settings.wakeword.intent_model,
                timeout_seconds=settings.wakeword.intent_timeout_seconds,
            )
            if settings.wakeword.verify == "intent"
            else None
        )
        self._gpio: GpioPttInput | None = None
        self._bluetooth_media: BluetoothMediaInput | None = None
        self._profile_inputs: list[ProfileInput] = []
        self._profile_buttons: dict[str, ButtonPtt] = {}
        self._input_recording_owner: str | None = None
        self._input_profiles = settings.ptt.devices
        if settings.ptt.knob_device:
            legacy_id = product_id(settings.ptt.knob_device)
            if not any(profile.id == legacy_id for profile in self._input_profiles):
                self._input_profiles += parse_profiles(json.dumps([{"id": legacy_id, "preset": "media_knob"}]))
        # ノブで回した音量は、回し終わってからまとめて保存し、書き込み回数を減らす。
        self._volume_save_timer: threading.Timer | None = None
        self._volume_save_lock = threading.Lock()
        self._dashboard_state.set_audio_muted(initial_muted)

    def _create_audio_input_stream(self, settings: Settings, audio_devices: Iterable[str]) -> AudioInputStream | None:
        """ウェイクワード有効時にPTTと共有するマイク入力を作成する。

        stt-gateway へストリーミングで送るときも作る。録りながら音声を渡せるのは、
        共有マイク入力から録る StreamRecorder だけのため。このときは常時聞く処理が無いため、
        録音が終わって購読者がいなくなったらマイクを閉じる。
        """
        if settings.dry_run or not (settings.wakeword.enabled or _uses_stt_stream(settings)):
            return None
        return AudioInputStream(
            audio_devices,
            settings.wakeword.capture_sample_rate,
            settings.audio.sample_rate,
            chunk_ms=settings.wakeword.chunk_ms,
            # ウェイクワードを使わないときは、PTTの録音中だけマイクを開く。
            stop_when_idle=not settings.wakeword.enabled,
        )

    def _create_lcd_display(self, settings: Settings) -> St7789TextDisplay | None:
        """設定に応じてLCD表示器を初期化する。"""
        if not settings.lcd.enabled:
            return None
        try:
            return St7789TextDisplay.create(settings.lcd)
        except Exception:
            log.exception("LCD表示を初期化できないため無効化します")
            return None

    def _create_dashboard_server(self, settings: Settings) -> DashboardServer | None:
        """設定に応じてHDMIダッシュボードサーバーを作成する。"""
        if not settings.dashboard.enabled:
            return None
        dashboard = settings.dashboard
        config = DashboardServerConfig(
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
        handlers = DashboardHandlers(
            control=self._handle_dashboard_control,
            event=self._handle_dashboard_event,
            terminal=_TerminalGateway(self),
        )
        return DashboardServer(self._dashboard_state, config, handlers)

    def run(self) -> None:
        """ARGOS を起動し、終了シグナルまで待機する。"""
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)
        log.info("ARGOS 起動: provider=%s 現在のエージェントスロット=%s", self._settings.agent.provider, self._agent.current_name)
        if self._dashboard_server is not None:
            self._dashboard_server.start()
        if self._audio_priority is not None:
            self._audio_priority.start()
        self._notice_speaker.start()
        self._android_notice.start()
        self._run_startup_sequence()
        self._auth_coord.try_face_auth("起動時", self._status.current_generation())
        self._set_ready_or_locked()
        if not self._settings.dry_run and self._settings.ptt.gpio is not None:
            self._gpio = GpioPttInput(self._settings.ptt.gpio, self._button.handle_press, self._button.handle_release)
        elif not self._settings.dry_run:
            log.info("ARGOS_PTT_GPIO が未設定のためGPIO PTT入力を無効化します")
        if not self._settings.dry_run and self._settings.ptt.bluetooth_mac:
            self._bluetooth_chime = BluetoothConnectionChime(self._play_bluetooth_chime, self._shutdown)
            self._bluetooth_media = BluetoothMediaInput(
                self._settings.ptt.bluetooth_mac,
                MediaButtonHandlers(
                    on_press=self._bluetooth_button.handle_press,
                    on_release=self._bluetooth_button.handle_release,
                    on_next=self._on_double_click,
                    on_previous=self._on_previous_slot,
                    on_cancel=self._bluetooth_button.cancel,
                ),
                self._shutdown,
                self._bluetooth_chime.update,
                should_ignore_device=lambda path: matches_device(path, self._input_profiles),
            )
        if not self._settings.dry_run:
            self._start_profile_inputs()
        self._start_wakeword_listener()
        self._prewarm_backchannel()
        self._auth_coord.announce_required()
        self._auth_coord.start_status_monitor()
        self._start_agent_delivery_monitor()
        self._start_agent_usage_monitor()
        self._start_wifi_status_monitor()
        self._start_bluetooth_status_monitor()
        if self._settings.dry_run:
            self._run_text_loop()
            return
        while not self._shutdown.is_set():
            time.sleep(0.2)

    def _run_text_loop(self) -> None:
        """DRY_RUN 用に標準入力から発話テキストを受け付ける。"""
        print("ARGOS DRY_RUN: テキストを入力してください。空行で終了、/next でスロット切替、/reset で現スロット初期化。")
        while not self._shutdown.is_set():
            try:
                text = input("> ").strip()
            except EOFError:
                break
            if not text:
                break
            if text == "/next":
                name = self._agent.next_slot()
                self._sync_agent_display()
                self._set_ready_or_locked()
                self._speech.speak_status(f"{name}に切り替えました")
                continue
            if text == "/reset":
                self._agent.reset_current()
                self._speech.speak_status("現在のセッションを新規会話にしました")
                continue
            if self._auth_coord.ensure_authenticated(text, self._status.current_generation()):
                self._greet_on_interaction()
                self._handle_text(text)

    def _start_agent_delivery_monitor(self) -> None:
        """Runner側で完了した未配信ジョブをダッシュボードへ反映する。"""
        if not hasattr(self._agent, "list_undelivered") or not hasattr(self._agent, "mark_delivered"):
            return
        self._agent_delivery_thread = threading.Thread(target=self._run_agent_delivery_monitor, daemon=True)
        self._agent_delivery_thread.start()

    def _run_agent_delivery_monitor(self) -> None:
        """Agent Runnerの未配信結果を定期的に回収する。"""
        while not self._shutdown.is_set():
            try:
                self._recover_runner_results()
                if not self._is_speech_busy() and not (self._pending_speech_thread and self._pending_speech_thread.is_alive()):
                    self._start_pending_slot_response()
            except Exception:
                log.exception("Agent Runner未配信ジョブの確認に失敗しました")
            self._shutdown.wait(5)

    def _recover_runner_results(self) -> None:
        """一回分の未配信結果を、履歴保存後だけ既読にする。"""
        list_undelivered = getattr(self._agent, "list_undelivered", None)
        mark_delivered = getattr(self._agent, "mark_delivered", None)
        if not callable(list_undelivered) or not callable(mark_delivered):
            raise RuntimeError("Agent Runnerの未配信回収機能がありません")
        for job in list_undelivered():
            if not isinstance(job, dict):
                continue
            job_id = str(job.get("job_id", ""))
            slot_name = str(job.get("slot_name", ""))
            provider = str(job.get("provider", ""))
            status = str(job.get("status", ""))
            result = str(job.get("result", "")).strip()
            error = str(job.get("error", "")).strip()
            response_target = str(job.get("response_target", "local"))
            generation = str(job.get("session_id", ""))
            if response_target in {"background", "background_local"} and generation and not self._matches_reply_generation(slot_name, provider, generation):
                log.info("以前の会話の後続回答を再生対象外にしました: job_id=%s", job_id)
                mark_delivered(job_id)
                continue
            if status == "completed" and result:
                self._deliver_runner_result(job_id, slot_name, provider, result, response_target)
                mark_delivered(job_id)
            elif status == "failed":
                self._deliver_runner_error(job_id, slot_name, provider, error, response_target)
                mark_delivered(job_id)

    def _deliver_runner_result(
        self,
        job_id: str,
        slot_name: str,
        provider: str,
        result: str,
        response_target: str = "local",
    ) -> None:
        """Runnerで完了した応答を会話履歴と通知へ反映する。"""
        if response_target in {"background", "background_local"}:
            self._deliver_background_result(job_id, (slot_name, provider), result, response_target == "background_local")
            return
        if response_target == "terminal":
            slot_key = _app_slot_key(slot_name, provider)
            was_reconciled = self._dashboard_state.reconcile_runner_result(
                slot_name,
                provider,
                result,
            )
            if not was_reconciled:
                self._dashboard_state.add_message_to_slot(slot_name, provider, "assistant", result)
            if not self._is_current_slot_key(slot_key):
                self._dashboard_state.set_slot_unread(slot_name, provider, True)
            self._dashboard_state.add_notification(
                f"{slot_name} 端末応答完了",
                "端末へ返せなかった応答を会話履歴に反映しました。",
                source="ARGOS",
            )
            log.info("Terminal向け未配信応答を画面だけへ反映しました: job_id=%s", job_id)
            self._save_conversation_history()
            return
        slot_key = _app_slot_key(slot_name, provider)
        self._dashboard_state.add_message_to_slot(slot_name, provider, "assistant", result)
        if response_target == "terminal":
            if not self._is_current_slot_key(slot_key):
                self._dashboard_state.set_slot_unread(slot_name, provider, True)
            self._dashboard_state.add_notification(
                f"{slot_name} 端末応答完了",
                "端末へ返せなかった応答を会話履歴に反映しました。",
                source="ARGOS",
            )
            log.info(
                "Terminal向け未配信応答を画面だけに反映しました: job_id=%s",
                job_id,
            )
            return
        self._pending_slot_speech[slot_key] = result
        if self._is_current_slot_key(slot_key):
            self._start_pending_slot_response()
        else:
            self._dashboard_state.set_slot_unread(slot_name, provider, True)
        self._dashboard_state.add_notification(
            f"{slot_name} 応答完了",
            "Runnerで完了した応答を会話履歴に反映しました。",
            source="ARGOS",
        )
        self._save_conversation_history()
        log.info("Agent Runner未配信応答を反映しました: job_id=%s slot=%s provider=%s", job_id, slot_name, provider)

    def _deliver_background_result(self, job_id: str, slot: tuple[str, str], result: str, is_local: bool) -> None:
        """後続回答の履歴IDをブラウザとそろえ、再回収でも表示を重ねない。"""
        name, provider = slot
        message_id = "subagent-" + job_id
        has_message = any(item.get("id") == message_id for item in self._dashboard_state.slot_messages(name, provider))
        if not has_message:
            self._dashboard_state.merge_slot_messages(name, provider, [{
                "id":message_id, "role":"assistant", "text":result, "streaming":False, "created_at":"",
            }])
            self._dashboard_state.set_slot_unread(name, provider, not self._is_current_slot_key(_app_slot_key(name, provider)))
            self._dashboard_state.add_notification(f"{name} 後続応答完了", "後から届いた回答を回収しました。", source="ARGOS")
        if is_local and not has_message:
            key = _app_slot_key(name, provider)
            previous = self._pending_slot_speech.get(key, "")
            self._pending_slot_speech[key] = previous + "\n" + result if previous else result
        self._conversation_store.save_histories(self._dashboard_state.export_histories())

    def _matches_reply_generation(self, name: str, provider: str, generation: str) -> bool:
        """会話リセット後に旧世代の回答を新しい会話へ混ぜない。"""
        from argos.services.agent.tmux.claude_client import ClaudeTmuxClient

        slot = next((slot for slot in self._settings.agent.slots if slot.name == name and slot.provider == provider), None)
        if slot is None or slot.slot_type == "remote" or slot.execution_mode != "tmux":
            return False
        state = ClaudeTmuxClient(self._settings, slot)._session.saved_state()
        return state is not None and state.session_id == generation

    def _deliver_runner_error(
        self,
        job_id: str,
        slot_name: str,
        provider: str,
        error: str,
        response_target: str = "local",
    ) -> None:
        """Runnerで失敗したジョブを通知へ反映する。"""
        if response_target == "terminal":
            log.info("Terminal向け未配信エラーの母艦通知を抑止しました: job_id=%s", job_id)
            return
        text = error or "Agent Runnerジョブに失敗しました"
        self._dashboard_state.add_error_notification(f"{slot_name} Runner", text[:300])
        log.info("Agent Runner未配信エラーを反映しました: job_id=%s slot=%s provider=%s", job_id, slot_name, provider)

    def _run_startup_sequence(self) -> None:
        """起動状態を画面へ出し、設定に応じて起動音を鳴らす。"""
        if self._settings.startup.splash_enabled:
            self._status.set_display("booting")
        else:
            self._status.set_display("ready")
        if self._settings.startup.sound_enabled and not self._settings.dry_run:
            try:
                self._audio.play_wav(build_startup_chime(self._settings.voicevox.sample_rate))
            except Exception as exc:
                log.exception("起動音の再生に失敗しました")
                self._report_error("起動音", exc)
        if self._settings.startup.splash_enabled and self._settings.startup.splash_seconds > 0:
            time.sleep(self._settings.startup.splash_seconds)
        self._status.set_display("ready")

    def _greet_on_interaction(self) -> None:
        """設定に応じて発話処理前の挨拶を読み上げる。"""
        if self._greeting is None:
            return
        greeting = self._greeting.greeting_on_interaction()
        if greeting:
            self._speech.speak_status(greeting)

    def _set_ready_or_locked(self) -> None:
        """認証状態に応じて待機表示またはロック表示へ切り替える。"""
        self._status.force_resting()

    def _sync_agent_display(self) -> None:
        """現在のエージェントスロットをダッシュボード表示へ反映する。"""
        self._dashboard_state.set_agent(
            self._agent.current_name,
            self._agent.current_provider,
            self._current_agent_model(),
            self._current_agent_usage_provider(),
        )
        load_history = getattr(self._agent, "load_current_history", None)
        if callable(load_history) and self._agent.current_provider == "remote":
            try:
                messages = load_history()
                if isinstance(messages, list):
                    self._dashboard_state.merge_slot_messages(
                        self._agent.current_name,
                        self._agent.current_provider,
                        messages,
                    )
                    self._save_conversation_history()
            except Exception:
                log.exception("リモートArgosの会話履歴を取得できませんでした")
        self._publish_agent_usage_pending()
        self._refresh_agent_usage()

    def _current_agent_model(self) -> str:
        """現在のスロット設定から表示・実行対象モデルを返す。"""
        for slot in self._settings.agent.slots:
            if slot.name == self._agent.current_name and slot.provider == self._agent.current_provider:
                return resolve_agent_slot_model(self._settings, slot)
        return ""

    def _current_agent_usage_provider(self) -> str:
        """現在スロットの利用枠取得に使うプロバイダを返す。"""
        for slot in self._settings.agent.slots:
            if slot.name == self._agent.current_name and slot.provider == self._agent.current_provider:
                if slot.slot_type == "remote" and slot.remote_provider.strip():
                    return slot.remote_provider.strip().lower()
                return slot.provider.strip().lower()
        return self._agent.current_provider.strip().lower()

    def _start_agent_usage_monitor(self) -> None:
        """現在エージェントの利用枠を定期的に取得する。"""
        if not self._agent_usage.providers:
            return
        self._agent_usage_monitor = PeriodicMonitor(
            "agent-usage",
            max(10.0, self._settings.agent_usage.refresh_seconds),
            self._refresh_agent_usage,
            self._shutdown,
        )
        self._agent_usage_monitor.start()

    def _publish_agent_usage_pending(self) -> None:
        """取得対象プロバイダをすべて取得待ちとして初期表示する。"""
        for provider in self._agent_usage.providers:
            if self._dashboard_state.has_agent_usage(provider):
                continue
            self._dashboard_state.set_agent_usage(
                provider,
                {
                    "provider": provider.lower(),
                    "available": False,
                    "label": "取得待ち",
                    "five_hour": None,
                    "weekly": None,
                    "other_text": "",
                    "error": "",
                },
            )

    def _refresh_agent_usage(self) -> None:
        """設定済みプロバイダの利用枠を取得してダッシュボードへ反映する。"""
        for provider in self._agent_usage.providers:
            snapshot = self._agent_usage.fetch(provider)
            self._dashboard_state.set_agent_usage(provider, snapshot.to_dict())

    def _start_wifi_status_monitor(self) -> None:
        """Wi-Fi接続状態を定期的にダッシュボードへ反映する。"""
        if self._dashboard_server is None:
            return
        self._wifi_status_monitor = PeriodicMonitor(
            "wifi-status",
            max(2.0, self._settings.wifi_status_refresh_seconds),
            self._refresh_wifi_status,
            self._shutdown,
        )
        self._wifi_status_monitor.start()

    def _refresh_wifi_status(self) -> None:
        """現在のWi-Fi状態をダッシュボード状態へ反映する。"""
        try:
            self._dashboard_state.set_wifi_status(read_wifi_status().to_dict())
        except Exception:
            log.exception("Wi-Fi状態の取得に失敗しました")

    def _start_bluetooth_status_monitor(self) -> None:
        """接続中Bluetooth機器の種類を定期的に更新する。"""
        if self._dashboard_server is None:
            return
        self._bluetooth_status_monitor = PeriodicMonitor(
            "bluetooth-status", 5.0, self._refresh_bluetooth_status, self._shutdown
        )
        self._bluetooth_status_monitor.start()

    def _refresh_bluetooth_status(self) -> None:
        """OSが認識するBluetooth接続種別をダッシュボードへ反映する。"""
        try:
            self._dashboard_state.set_bluetooth_devices(read_connected_bluetooth_types())
        except Exception:
            log.exception("Bluetooth接続状態の取得に失敗しました")

    def _play_bluetooth_chime(self, connected: bool) -> None:
        """発話ミュート・録音・他アプリ優先中は避けて短い接続音を鳴らす。"""
        if self._settings.dry_run or self._speech.is_muted() or self._recorder.is_recording or self._audio.is_held:
            return
        try:
            self._audio.play_wav(build_bluetooth_chime(connected, self._settings.voicevox.sample_rate))
        except Exception:
            log.exception("Bluetoothボタンの%s音を再生できませんでした", "接続" if connected else "切断")

    def _on_ptt_press(self) -> None:
        """PTT 押下時に録音を開始する。"""
        self._speech_route.use_mothership()
        self._input_recording_owner = None
        if not self._is_microphone_enabled():
            # マイクOFFでも録音・認証はしないが、スクリーンセーバーだけは解除する。
            log.info("マイクOFFのためPTT押下を無視します（画面のみ起こす）")
            self._dashboard_state.wake_display()
            return
        log.info("PTT ON: 録音開始")
        if self._wakeword_listener is not None:
            self._wakeword_listener.disarm_followup()
        if self._wakeword_recording.is_set():
            log.info("ウェイクワード録音中のPTT押下を発話継続として扱います")
            self._wakeword_ptt_hold.set()
            self._wakeword_confirmed_by_ptt.set()
            self._wakeword_awaiting_verification.clear()
            generation = self._cancel_active_audio()
            if self._is_auth_locked():
                self._status.set(generation, "auth_listening")
            else:
                self._status.set(generation, "listening")
            return
        generation = self._cancel_active_audio()
        if self._is_auth_locked():
            self._status.set(generation, "auth_listening")
            # ロック中はPTT押下のたびにアラート音を鳴らす（認証実績の有無に依らない）。
            self._auth_coord.play_lock_warning()
        else:
            self._status.set(generation, "listening")
        stream = self._open_utterance_stream(self._settings.audio.sample_rate)
        if stream is None:
            self._recorder.start()
        else:
            self._recorder.start(on_audio=stream.feed)

    def _on_ptt_release(self) -> None:
        """PTT 解放時に録音を停止し、処理スレッドを開始する。"""
        if not self._is_microphone_enabled():
            log.info("マイクOFFのためPTT解放を無視します")
            return
        log.info("PTT OFF: 録音停止と処理開始")
        if self._wakeword_ptt_hold.is_set():
            log.info("ウェイクワード録音のPTT継続を解除します")
            self._wakeword_ptt_hold.clear()
            return
        generation = self._status.current_generation()
        if self._is_auth_locked():
            self._status.set(generation, "authenticating")
        else:
            self._status.set(generation, "transcribing")
        self._worker = threading.Thread(target=self._process_recording, daemon=True)
        self._worker.start()

    def _on_double_click(self) -> None:
        """ダブルクリックでエージェントスロットを切り替える。"""
        self._speech_route.use_mothership()
        self._slot_announcer.cancel()
        self._audio.cancel()
        name = self._agent.next_slot()
        self._sync_agent_display()
        self._set_ready_or_locked()
        log.info("エージェントスロット切替: %s", name)
        self._slot_announcer.request(name)

    def _previous_cycle_slot(self) -> AgentSlot | None:
        """PTT巡回対象のうち、現在の前の会話スロットを返す。スロットがなければNone。"""
        candidates = [slot for slot in self._settings.agent.slots if slot.ptt_cycle]
        if not candidates:
            candidates = list(self._settings.agent.slots)
        if not candidates:
            return None
        current = (self._agent.current_name, self._agent.current_provider)
        current_index = next(
            (index for index, slot in enumerate(candidates) if (slot.name, slot.provider) == current),
            0,
        )
        return candidates[(current_index - 1) % len(candidates)]

    def _on_previous_slot(self) -> None:
        """PTT巡回対象のうち前の会話スロットへ切り替える。"""
        self._speech_route.use_mothership()
        previous = self._previous_cycle_slot()
        if previous is None:
            return
        self._slot_announcer.cancel()
        self._audio.cancel()
        name = self._agent.select_slot(previous.name, previous.provider)
        self._sync_agent_display()
        self._set_ready_or_locked()
        log.info("エージェントスロット逆順切替: %s", name)
        self._slot_announcer.request(name)

    def _announce_slot_switch(self, name: str, should_cancel: Callable[[], bool]) -> None:
        """最後に選んだスロットだけを案内し、取り消されていなければ未読応答を読む。"""
        def cancelled() -> bool:
            """次の操作または終了で案内を無効にする。"""
            return should_cancel() or self._shutdown.is_set()

        self._speech.speak_status(f"{name}に切り替えました", should_cancel=cancelled)
        if not cancelled():
            self._start_pending_slot_response()

    def _is_ptt_recording(self) -> bool:
        """PTTの録音中、またはウェイクワード録音をPTTで継続中ならTrueを返す。"""
        return bool(self._recorder.is_recording or self._wakeword_ptt_hold.is_set())

    def _start_profile_inputs(self) -> None:
        """製品ID別の設定で、USB・Bluetooth共通の入力監視を起動する。"""
        for profile in self._input_profiles:
            identity = profile.id
            self._profile_buttons[identity] = ButtonPtt(
                PttHandlers(
                    on_press=lambda identity=identity: self._profile_record(identity, True),
                    on_release=lambda identity=identity: self._profile_record(identity, False),
                    on_double_click=self._on_double_click,
                    on_cancel=lambda identity=identity: self._cancel_profile_record(identity),
                ),
                should_record_short_press=self._is_auth_locked,
                timing=self._settings.ptt.double_click,
            )
            profile_input = ProfileInput(
                profile,
                lambda action, value, amount, identity=identity: self._on_profile_action(identity, action, value, amount),
                lambda identity=identity: self._profile_disconnected(identity),
                self._shutdown,
            )
            profile_input.start()
            self._profile_inputs.append(profile_input)

    def _profile_record(self, identity: str, pressed: bool) -> None:
        """別機器で始めた録音を奪わず、所有する機器だけが停止・送信する。"""
        if pressed:
            if self._is_ptt_recording():
                return
            self._on_ptt_press()
            if self._is_ptt_recording():
                self._input_recording_owner = identity
        elif self._input_recording_owner == identity:
            self._input_recording_owner = None
            self._on_ptt_release()

    def _cancel_profile_record(self, identity: str) -> None:
        """その機器で始めた録音だけを取り消す。"""
        if self._input_recording_owner == identity:
            self._input_recording_owner = None
            self._on_cancel()

    def _profile_disconnected(self, identity: str) -> None:
        """切断時はPTTタイマーと、その機器の録音を取り消す。"""
        self._profile_buttons[identity].cancel()
        self._cancel_profile_record(identity)

    def _on_profile_action(self, identity: str, action: str, value: int, amount: int) -> None:
        """入力方式によらない共通操作を、既存のアプリ機能へ渡す。"""
        if action == "ptt":
            button = self._profile_buttons[identity]
            (button.handle_press if value else button.handle_release)()
        elif action == "record_toggle":
            self._profile_record(identity, not self._is_ptt_recording())
        elif action in {"volume_up", "volume_down"}:
            self._on_knob_volume(amount if action == "volume_up" else -amount)
        elif action == "slot_next":
            self._on_double_click()
        elif action == "slot_previous":
            self._on_previous_slot()
        elif action == "cancel":
            self._on_cancel()

    def _on_knob_toggle(self) -> None:
        """ノブの押し込みごとに、録音の開始と停止・送信を切り替える。"""
        if self._is_ptt_recording():
            self._on_ptt_release()
        else:
            self._on_ptt_press()

    def _on_knob_disconnect(self) -> None:
        """ノブが抜かれたら、ノブで始めた可能性のある録音を破棄する。"""
        if self._recorder.is_recording:
            self._on_cancel()

    def _on_knob_volume(self, delta: int) -> None:
        """ノブの回転でARGOSの読み上げ音量を上げ下げする。"""
        volume = self._audio.set_volume(self._audio.volume + delta)
        self._dashboard_state.set_audio_volume(volume)
        with self._volume_save_lock:
            if self._volume_save_timer is not None:
                self._volume_save_timer.cancel()
            self._volume_save_timer = threading.Timer(1.0, self._save_audio_state)
            self._volume_save_timer.daemon = True
            self._volume_save_timer.start()

    def _on_cancel(self) -> None:
        """処理中の音声入出力をキャンセルする。"""
        self._input_recording_owner = None
        log.info("キャンセル要求: 録音破棄と再生停止")
        self._recorder.cancel()
        self._discard_utterance_stream()
        self._cancel_active_audio()
        self._set_ready_or_locked()

    def _start_wakeword_listener(self) -> None:
        """設定されていればLiveKitウェイクワード監視を開始する。"""
        if not self._settings.wakeword.enabled or self._settings.dry_run:
            return
        try:
            wakeword = self._settings.wakeword
            self._wakeword_listener = WakeWordListener(
                WakeWordInput(
                    devices=self._settings.audio.input_devices or (self._settings.audio.input_device,),
                    capture_sample_rate=wakeword.capture_sample_rate,
                    audio_source=self._audio_input_stream,
                ),
                WakeWordDetection(
                    model_dir=wakeword.model_dir,
                    threshold=wakeword.threshold,
                    listen_mode=self._settings.listen_mode,
                    interval_seconds=wakeword.interval_seconds,
                    chunk_ms=wakeword.chunk_ms,
                    min_actual_seconds=wakeword.min_actual_seconds,
                    score_log_path=wakeword.score_log_path,
                    embedding_hef_path=wakeword.embedding_hef,
                ),
                WakeWordCallbacks(
                    on_recording_ready=self._on_wakeword_recording_ready,
                    on_detected=self._on_wakeword_detected,
                    on_followup_expired=self._on_wakeword_followup_expired,
                    should_continue_recording=self._should_continue_wakeword_recording,
                    on_recording_audio=self._on_wakeword_recording_audio if self._stt_stream is not None else None,
                ),
                UtteranceRecording(
                    min_seconds=wakeword.record_min_seconds,
                    max_seconds=wakeword.record_max_seconds,
                    silence_seconds=wakeword.record_silence_seconds,
                    pre_roll_seconds=wakeword.pre_roll_seconds,
                    silence_rms_threshold=self._settings.silence_rms_threshold,
                    followup_seconds=wakeword.followup_seconds,
                ),
                SpeechEndpoint(
                    mode=wakeword.endpoint_mode,
                    vad_model_path=wakeword.vad_model_path,
                    vad_threshold=wakeword.vad_threshold,
                    vad_start_seconds=wakeword.vad_start_seconds,
                    vad_min_silence_seconds=wakeword.vad_min_silence_seconds,
                    vad_check_seconds=wakeword.vad_check_seconds,
                ),
            )
            self._wakeword_listener.start()
            label = "VAD常時受付" if self._settings.listen_mode == "vad" else "ウェイクワード監視"
            self._dashboard_state.add_notification("音声入力", f"{label}を開始しました。", source="ARGOS")
        except Exception as exc:
            log.exception("ウェイクワード監視を開始できません")
            self._report_error("ウェイクワード", exc)

    def _on_wakeword_detected(self, followup: bool = False) -> bool:
        """ウェイクワード検知時に画面状態と音声出力を録音向けへ切り替える。

        followup=True は追いかけ受付窓の中でウェイクワード無しに検知した発話を表す。
        この場合は継続受付状態からの遷移を許し、TTS直後のクールダウンも無視する。
        """
        if self._shutdown.is_set():
            return False
        self._speech_route.use_mothership()
        if not self._is_microphone_enabled():
            log.info("マイクOFFのためウェイクワード検知を無視します")
            return False
        if self._recorder.is_recording:
            log.info("PTT録音中のためウェイクワード検知を無視します")
            return False
        # バージイン: AEC前提でTTS読み上げ中でも割り込みを許可する（追いかけ受付は対象外）。
        bargein = self._settings.wakeword.bargein_enabled and not followup
        acceptable_status = ["ready", "locked"]
        if followup:
            acceptable_status.append("followup")
        if bargein:
            acceptable_status.append("speaking")
        status_code = self._dashboard_state.snapshot().get("status", {}).get("code")
        if status_code not in acceptable_status:
            log.info("受付可能状態ではないためウェイクワード検知を無視します: status=%s", status_code)
            return False
        if getattr(self._audio, "is_playing", False) or status_code == "speaking":
            if not bargein:
                log.info("読み上げ中のためウェイクワード検知を無視します")
                return False
            if self._speech.is_speaking_wakeword():
                log.info("自己ウェイクワード読み上げ中のためバージインを抑止します")
                return False
            log.info("バージイン: 読み上げを止めて録音へ切り替えます")
        if not followup and not bargein and self._speech.is_tts_cooldown_active():
            log.info("読み上げ直後のためウェイクワード検知を無視します")
            return False
        log.info("追いかけ受付の発話を受け取りました" if followup else "ウェイクワード検知を受け取りました")
        self._wakeword_recording.set()
        self._wakeword_ptt_hold.clear()
        self._wakeword_confirmed_by_ptt.clear()
        if followup or self._settings.wakeword.verify == "off":
            self._wakeword_awaiting_verification.clear()
        else:
            self._wakeword_awaiting_verification.set()
        generation = self._cancel_active_audio()
        if self._is_auth_locked():
            self._status.set(generation, "auth_listening")
        else:
            self._status.set(generation, "listening")
        self._open_utterance_stream(WAKEWORD_SAMPLE_RATE)
        return True

    def _on_wakeword_recording_ready(self, wav_path: str, followup: bool = False) -> None:
        """ウェイクワード後に録音されたWAVを処理スレッドへ渡す。"""
        self._wakeword_recording.clear()
        self._wakeword_ptt_hold.clear()
        stream = self._take_utterance_stream()
        if self._shutdown.is_set() or not self._is_microphone_enabled():
            if stream is not None:
                stream.close()
            self._wakeword_awaiting_verification.clear()
            self._remove_recording_file(wav_path)
            return
        generation = self._status.current_generation()
        if self._is_auth_locked():
            self._status.set(generation, "authenticating")
        else:
            self._status.set(generation, "transcribing")
        self._worker = threading.Thread(
            target=self._process_wakeword_recording, args=(wav_path, followup, stream), daemon=True
        )
        self._worker.start()

    def _on_wakeword_followup_expired(self) -> None:
        """追いかけ受付窓が無音のまま締め切られたら通常の待機表示へ戻す。"""
        if self._shutdown.is_set():
            return
        if self._dashboard_state.status_code() == "followup":
            self._set_ready_or_locked()

    def _arm_followup_window(self) -> None:
        """応答のTTS後、認証済みなら追いかけ受付窓を開いて継続受付表示にする。"""
        if self._wakeword_listener is None or self._settings.wakeword.followup_seconds <= 0:
            return
        if self._shutdown.is_set() or not self._is_microphone_enabled() or self._is_auth_locked():
            return
        # 直後に別の録音が始まっていたら継続受付窓は開かない
        if self._recorder.is_recording or self._wakeword_recording.is_set():
            return
        self._wakeword_listener.arm_followup()
        self._status.set(self._status.current_generation(), "followup")

    def _process_wakeword_recording(
        self, wav_path: str, followup: bool = False, stream: SttStreamUtterance | None = None
    ) -> None:
        """ウェイクワード検知後のWAVをSTT、LLMエージェント、TTSの順に処理する。

        stream はストリーミングで送った同じ発話。あればその文字起こしと最初の返事を使う。
        """
        token = self._status.current_generation()
        handled = False
        try:
            level = check_audio_level(wav_path)
            log.info("ウェイクワード後録音音量: RMS=%.1f", level)
            try:
                transcript = self._transcribe_recording(wav_path, stream)
            except Exception as exc:
                log.exception("ウェイクワード後の文字起こしに失敗しました")
                self._report_error("文字起こし", exc)
                return
            if not transcript:
                log.info("ウェイクワード後の文字起こし結果が空でした: wav=%s RMS=%.1f", wav_path, level)
                # ロック中なら無言でも顔認証で解除を試す（PTT短押し想定）。
                if self._is_auth_locked():
                    self._auth_coord.ensure_authenticated("", token)
                    return
                if not followup:
                    self._save_wakeword_false_positive(wav_path, "stt_empty", level)
                self._dashboard_state.add_error_notification("文字起こし", "音声を認識できませんでした。")
                return
            # 追いかけ受付ではウェイクワードを言っていないため、呼びかけの確かめと除去は行わない
            if not followup:
                verify_mode = "off" if self._wakeword_confirmed_by_ptt.is_set() else self._settings.wakeword.verify
                checked = check_wakeword_utterance(transcript, self._settings.wakeword.aliases, verify_mode)
                if isinstance(checked, RejectedUtterance):
                    self._reject_wakeword_utterance(wav_path, checked.reason, level)
                    return
                if checked.is_verified:
                    # 話題に出しただけの「アルゴス」も、音としては本物の呼びかけなので正例にする
                    log.info("文字起こしで呼びかけを確かめました: near_sound=%s", checked.is_near_sound)
                    self._save_wakeword_positive(wav_path)
                if verify_mode == "intent" and not self._is_addressed_to_argos(checked.transcript):
                    log.info("ARGOSへの話しかけではないため、ウェイクワードの検知を破棄します")
                    return
                transcript = checked.text
            elif self._settings.wakeword.verify == "intent" and not self._continues_conversation(transcript):
                # 応答のあとに家族へ返した言葉を、依頼として拾わない。呼びかけを含まないので候補にもしない
                log.info("追いかけ受付の発話はARGOSとの会話の続きではないため破棄します")
                return
            if self._auth_coord.ensure_authenticated(transcript, token):
                self._greet_on_interaction()
                self._handle_transcript(transcript, stream)
                handled = True
        except Exception as exc:
            log.exception("ウェイクワード後の音声処理に失敗しました")
            self._report_error("録音", exc)
            self._speech.speak_status(f"処理に失敗しました。{exc}")
        finally:
            if stream is not None:
                stream.close()
                self._save_stream_debug_recording(wav_path, stream, "followup" if followup else "wakeword")
            self._wakeword_recording.clear()
            self._wakeword_ptt_hold.clear()
            self._wakeword_awaiting_verification.clear()
            self._remove_recording_file(wav_path)
            self._status.finish(token)
        # 応答が完了したら、次の発話を待つ追いかけ受付窓を開く（継続会話）
        if handled:
            self._arm_followup_window()

    def _is_addressed_to_argos(self, transcript: str) -> bool:
        """発話がARGOSへの話しかけかを判定する。判定できなかったときは受け付ける。

        判定のLLMが止まっていても、呼びかけには応答できるようにするため。
        """
        if self._addressing_judge is None:
            return True
        decision = self._addressing_judge.judge(transcript)
        log.info(
            "話しかけの判定: addressed=%s reason=%s elapsed=%.0fms",
            decision.is_addressed,
            decision.reason,
            decision.elapsed_ms,
        )
        return decision.is_addressed is not False

    def _continues_conversation(self, transcript: str) -> bool:
        """応答直後の発話が、直前のやりとりの続きかを判定する。判定できなかったときは受け付ける。"""
        if self._addressing_judge is None:
            return True
        previous = last_conversation_turn(self._dashboard_state.snapshot()["messages"])
        if previous is None:
            return True
        decision = self._addressing_judge.judge_followup(previous, transcript)
        log.info(
            "会話の続きの判定: continues=%s reason=%s elapsed=%.0fms",
            decision.is_addressed,
            decision.reason,
            decision.elapsed_ms,
        )
        return decision.is_addressed is not False

    def _reject_wakeword_utterance(self, wav_path: str, reason: str, rms: float) -> None:
        """呼びかけを確かめられなかった発話を破棄し、誤検知の候補として残す。

        呼びかけが無いときは、テレビや会話への誤反応なので、読み上げも通知もせずに待機へ戻す。
        """
        # 文字起こしの本文は家族や仕事の会話を含むため、ログに出さない
        log.info("ウェイクワードの検知を破棄します: reason=%s RMS=%.1f", reason, rms)
        self._save_wakeword_false_positive(wav_path, reason, rms)
        if reason == "wakeword_only":
            self._dashboard_state.add_error_notification("文字起こし", "呼びかけ以外の音声を認識できませんでした。")

    def _save_wakeword_false_positive(self, wav_path: str, reason: str, rms: float) -> None:
        """破棄したウェイクワード録音を再学習候補として退避する。"""
        if not self._settings.wakeword.false_positive_capture:
            return
        try:
            saved_dir = save_false_positive_candidate(
                wav_path,
                self._settings.wakeword.false_positive_dir,
                reason=reason,
                rms=rms,
            )
            log.info("ウェイクワード誤検知候補を保存しました: %s", saved_dir)
        except (OSError, ValueError) as exc:
            log.warning("ウェイクワード誤検知候補を保存できませんでした: %s", exc)

    def _save_wakeword_positive(self, wav_path: str) -> None:
        """呼びかけと確かめた録音の検知直前の音声を、正例の候補として退避する。"""
        if not self._settings.wakeword.positive_capture:
            return
        listener = self._wakeword_listener
        try:
            saved_dir = save_positive_candidate(
                wav_path,
                self._settings.wakeword.false_positive_dir,
                pre_roll_seconds=self._settings.wakeword.pre_roll_seconds,
                score=listener.last_detected_score if listener is not None else None,
            )
            log.info("ウェイクワード正例候補を保存しました: %s", saved_dir)
        except (OSError, ValueError, EOFError, wave.Error) as exc:
            log.warning("ウェイクワード正例候補を保存できませんでした: %s", exc)

    def _should_continue_wakeword_recording(self) -> bool:
        """PTT押下でウェイクワード後録音を継続するか返す。"""
        return self._wakeword_ptt_hold.is_set()

    def _cancel_active_audio(self) -> int:
        """再生中と未再生の読み上げチャンクを無効化し、新しい世代を返す。"""
        self._slot_announcer.cancel()
        generation = self._status.invalidate()
        self._audio.cancel()
        return generation

    def _current_cancel_generation(self) -> int:
        """現在の世代トークンを返す。"""
        return self._status.current_generation()

    def _terminal_list_slots(self) -> dict[str, object]:
        """PiZero端末向けにエージェントスロット一覧と現在スロットを返す。"""
        current_name = self._agent.current_name
        current_provider = self._agent.current_provider
        current_model = self._current_agent_model()
        slots = [
            {
                "name": slot.name,
                "provider": slot.provider,
                "type": slot.slot_type,
                "execution_mode": slot.execution_mode,
                "model": resolve_agent_slot_model(self._settings, slot),
                "usage_provider": slot.remote_provider.strip().lower() if slot.slot_type == "remote" and slot.remote_provider.strip() else slot.provider.strip().lower(),
                "active": slot.name == current_name and slot.provider == current_provider,
            }
            for slot in self._settings.agent.slots
        ]
        return {
            "slots": slots,
            "current": {"name": current_name, "provider": current_provider, "model": current_model},
        }

    def _terminal_next_slot(self, *, speaks_on_terminal: bool = False) -> dict[str, object]:
        """PiZero端末のダブルクリックに対応して次のスロットへ巡回切替する。

        スロットは母艦・ダッシュボード・端末で共有するため、切替は目の前の端末にも
        反映する。母艦側では切替を案内せず、表示だけ更新して切替後の現在スロットを返す。
        ``speaks_on_terminal`` が真なら、未読応答を母艦で読まずに残す（端末へ返すため）。
        """
        self._status.invalidate()
        name = self._agent.next_slot()
        self._complete_terminal_slot_switch(speaks_on_terminal=speaks_on_terminal)
        log.info("端末操作でエージェントスロット切替: %s", name)
        return self._terminal_list_slots()

    def _terminal_previous_slot(self, *, speaks_on_terminal: bool = False) -> dict[str, object]:
        """端末の前スロット操作に対応して、PTT巡回対象のうち前のスロットへ切り替える。

        次スロットと同じく母艦側では切替を案内せず、切替後の現在スロットを返す。
        """
        previous = self._previous_cycle_slot()
        if previous is None:
            return self._terminal_list_slots()
        return self._terminal_select_slot(previous.name, previous.provider, speaks_on_terminal=speaks_on_terminal)

    def _terminal_select_slot(self, name: str, provider: str, *, speaks_on_terminal: bool = False) -> dict[str, object]:
        """端末操作で指定されたエージェントスロットへ切り替える。"""
        selected = self._agent.select_slot(name.strip(), provider.strip())
        self._status.invalidate()
        self._complete_terminal_slot_switch(speaks_on_terminal=speaks_on_terminal)
        log.info("端末操作でエージェントスロット選択: %s (%s)", selected, provider)
        return self._terminal_list_slots()

    def _terminal_slot_history(self, name: str, provider: str) -> dict[str, object]:
        """Argos間同期向けに指定スロットの会話履歴を返す。"""
        known = any(slot.name == name and slot.provider == provider for slot in self._settings.agent.slots)
        if not known:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        return {"messages": self._dashboard_state.slot_messages(name, provider)}

    def _complete_terminal_slot_switch(self, *, speaks_on_terminal: bool) -> None:
        """端末からの切替後に表示状態と未読応答を現在スロットへ同期する。

        端末が案内を受け取るときは、未読応答を母艦で読まずに残し、端末へ返す側に任せる。
        """
        self._slot_announcer.cancel()
        self._audio.cancel()
        self._sync_agent_display()
        self._set_ready_or_locked()
        if not speaks_on_terminal:
            self._start_pending_slot_response()

    def _terminal_switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[dict[str, object]]:
        """端末からスロットを切り替え、切替の案内と未読応答を端末で鳴らすイベントとして返す。

        ボタンを押した端末の利用者に聞かせるため、母艦のスピーカーでは鳴らさない。
        """
        switch = self._terminal_next_slot if is_next else self._terminal_previous_slot
        listing = switch(speaks_on_terminal=True)
        name = self._agent.current_name
        slot_key = _app_slot_key(name, self._agent.current_provider)
        announcement = f"{name}に切り替えました"
        yield {"event": "slot", "text": announcement, **listing}
        yield from self._unread_response_events(announcement, slot_key, want_audio)

    def _terminal_select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[dict[str, object]]:
        """画面で選んだスロットへ切り替え、未読応答を選んだ画面で鳴らすイベントとして返す。

        選んだ利用者に聞かせるため、母艦のスピーカーや通知の受け口では鳴らさない。
        利用者は画面で選び先を見ているので、切替の案内は付けない。
        """
        listing = self._terminal_select_slot(name, provider, speaks_on_terminal=True)
        slot_key = _app_slot_key(self._agent.current_name, self._agent.current_provider)
        yield {"event": "slot", "text": "", **listing}
        yield from self._unread_response_events("", slot_key, want_audio)

    def _unread_response_events(self, announcement: str, slot_key: str, want_audio: bool) -> Iterator[dict[str, object]]:
        """現在スロットの未読応答を取り出し、文と音声のイベントで返す。未読の印はここで消す。"""
        response = self._take_pending_slot_response()
        if want_audio:
            yield from self._terminal_slot_audio_events(announcement, response, slot_key)
        elif response:
            yield {"event": "text", "delta": response}
        yield {"event": "done", "text": response}

    def _terminal_slot_audio_events(self, announcement: str, response: str, slot_key: str) -> Iterator[dict[str, object]]:
        """案内の音声に続けて、未読応答の本文と文ごとの音声を返す。ミュート中は本文だけを返す。"""
        if self._speech.is_muted():
            if response:
                yield {"event": "text", "delta": response}
            return
        wav_data = self._speech.synthesize_status_audio(announcement, slot_key) if announcement else None
        if wav_data is not None:
            yield {"event": "audio", "format": "wav", "data": base64.b64encode(wav_data).decode("ascii")}
        if not response:
            return
        for kind, payload in self._speech.synthesize_response_stream([response], slot_key):
            if kind == "text":
                yield {"event": "text", "delta": str(payload)}
            elif isinstance(payload, (bytes, bytearray)):
                yield {"event": "audio", "format": "wav", "data": base64.b64encode(payload).decode("ascii")}

    def _terminal_progress_event(self, text: str, slot_key: str) -> dict[str, object] | None:
        """短い進捗音声を内容ハッシュURLで参照できるSSEイベントにする。"""
        wav_data = self._speech.synthesize_status_audio(text, slot_key)
        if wav_data is None:
            return None
        asset_id = hashlib.sha256(wav_data).hexdigest()
        with self._terminal_progress_audio_lock:
            self._terminal_progress_audio_assets[asset_id] = wav_data
            self._terminal_progress_audio_assets.move_to_end(asset_id)
            while len(self._terminal_progress_audio_assets) > TERMINAL_PROGRESS_AUDIO_ASSET_LIMIT:
                self._terminal_progress_audio_assets.popitem(last=False)
        return {
            "event": "progress",
            "text": text,
            "format": "wav",
            "url": f"/api/terminal/progress-audio/{asset_id}.wav",
        }

    def _terminal_progress_audio(self, asset_id: str) -> bytes | None:
        """登録済み進捗音声を取得し、LRU上の最終利用位置も更新する。"""
        with self._terminal_progress_audio_lock:
            wav_data = self._terminal_progress_audio_assets.get(asset_id)
            if wav_data is not None:
                self._terminal_progress_audio_assets.move_to_end(asset_id)
            return wav_data

    def _start_terminal_agent_stream(
        self,
        prompt: str,
        slot_name: str,
        slot_provider: str,
    ) -> TerminalAgentStreamState:
        """最初の応答待ち中も進捗イベントを返せるようエージェント読取を別スレッドで始める。"""
        state = TerminalAgentStreamState(events=queue.Queue())

        def read_agent_stream() -> None:
            """エージェント差分または例外を順番どおりキューへ渡す。"""
            try:
                for delta in self._terminal_agent_stream(
                    prompt,
                    slot_name,
                    slot_provider,
                    state.record_completion,
                ):
                    state.events.put(delta)
            except Exception as exc:
                state.events.put(exc)
            finally:
                state.events.put(None)

        threading.Thread(target=read_agent_stream, name="terminal-agent-stream", daemon=True).start()
        return state

    def _wait_for_terminal_first_delta(
        self,
        stream_state: TerminalAgentStreamState,
        slot_key: str,
        has_left_slot: Callable[[], bool],
    ) -> Generator[dict[str, object], None, str | None]:
        """最初の応答差分まで待ち、長引く間はキャッシュ可能な進捗音声を返す。

        端末が別のスロットへ切り替えた後は、元のスロットの進捗音声を端末で鳴らさない。
        """
        timeout_seconds = max(0.0, self._settings.agent_progress.first_delay_seconds)
        while True:
            try:
                item = stream_state.events.get(timeout=timeout_seconds)
            except queue.Empty:
                phrase = _select_progress_wait_phrase(self._settings.agent_progress.wait_phrases)
                progress_event = None if has_left_slot() else self._terminal_progress_event(phrase, slot_key)
                if progress_event is not None:
                    yield progress_event
                timeout_seconds = max(0.1, self._settings.agent_progress.interval_seconds)
                continue
            if isinstance(item, Exception):
                raise item
            return item

    def _terminal_queued_deltas(
        self,
        stream_state: TerminalAgentStreamState,
        first_delta: str | None,
    ) -> Iterator[str]:
        """先読み済みの最初の差分と後続キューを一つの応答ストリームに戻す。"""
        if first_delta is None:
            return
        yield first_delta
        while True:
            item = stream_state.events.get()
            if isinstance(item, Exception):
                raise item
            if item is None:
                return
            yield item

    def _terminal_agent_deltas_with_progress(
        self,
        prompt: str,
        slot_key: str,
        target_slot: tuple[str, str],
        want_audio: bool,
        first_reply: Callable[[], str | None] | None = None,
    ) -> Generator[dict[str, object], None, tuple[Iterator[str], TerminalAgentStreamState | None]]:
        """Web音声ターンだけ進捗音声を先行させ、後続の回答差分列を返す。

        first_reply を渡すと（端末のストリーミング）、stt-gateway が作った最初の返事を開始の声かけに使う。
        """
        target_name, target_provider = target_slot
        if not want_audio or not self._settings.agent_progress.voice:
            return self._terminal_agent_stream(prompt, target_name, target_provider), None
        start_phrase = (first_reply() if first_reply is not None else None) or _select_progress_start_phrase(
            prompt,
            self._acknowledgement,
            self._settings.agent_progress.start_phrases,
        )
        progress_event = self._terminal_progress_event(start_phrase, slot_key)
        if progress_event is not None:
            yield progress_event
        stream_state = self._start_terminal_agent_stream(prompt, target_name, target_provider)
        has_left_slot = self._terminal_slot_left_check(slot_key, bool(target_name))
        first_delta = yield from self._wait_for_terminal_first_delta(stream_state, slot_key, has_left_slot)
        return self._terminal_queued_deltas(stream_state, first_delta), stream_state

    def _terminal_slot_left_check(self, slot_key: str, is_explicit_slot: bool) -> Callable[[], bool]:
        """端末の会話の途中で、利用者が別のスロットへ切り替えたかを判定する関数を返す。

        スロットを指定した会話（グリッドの画面など）は、選択中のスロットと関係なく続けるため対象外にする。
        """
        if is_explicit_slot:
            return lambda: False
        return lambda: not self._is_current_slot_key(slot_key)

    def _terminal_process_turn(
        self,
        wav_bytes: bytes | None = None,
        *,
        text: str | ObservedTerminalInput | None = None,
        want_audio: bool = True,
        slot_name: str = "",
        slot_provider: str = "",
        first_reply: Callable[[], str | None] | None = None,
    ) -> Iterator[dict[str, object]]:
        """端末ターンを処理し、SSE用イベントを順に生成する。

        入力は録音WAV(``wav_bytes``)またはテキスト(``text``)のどちらか一方。
        音声入力のときはSTTで文字起こしし、テキスト入力のときはそのまま使う。
        ``want_audio`` が True のときは応答をTTS合成したWAVも返し、False の
        ときは応答テキストの差分だけを返す（母艦のスピーカーでは再生しない）。
        発話・応答はダッシュボードにも記録し、後から追跡できるようにする。
        """
        text, agent_stream = split_terminal_input(text)
        has_explicit_slot = bool(slot_name or slot_provider)
        if has_explicit_slot and (not slot_name or not slot_provider):
            yield {"event": "error", "message": "スロット名とproviderが必要です"}
            return
        if not has_explicit_slot:
            slot_name = self._agent.current_name
            slot_provider = self._agent.current_provider
        if not any(
            slot.name == slot_name and slot.provider == slot_provider
            for slot in self._settings.agent.slots
        ):
            yield {"event": "error", "message": "エージェントスロットが見つかりません"}
            return
        slot_key = _app_slot_key(slot_name, slot_provider)
        # 端末ターンの進行を母艦ダッシュボードの状態枠へも反映する。
        token = self._status.current_generation()
        # 端末PTTでもキオスク画面のスクリーンセーバーを解除する。
        self._dashboard_state.wake_display()
        tmp_path = ""
        try:
            # --- 入力段: テキストならそのまま、音声ならSTTで文字起こしする ---
            if text is not None:
                transcript = text.strip()
                if not transcript:
                    log.info("端末テキストターンの入力が空でした")
                    yield {"event": "error", "message": "テキストが空です"}
                    return
            else:
                with tempfile.NamedTemporaryFile(prefix="argos-terminal-", suffix=".wav", delete=False) as tmp:
                    tmp.write(wav_bytes or b"")
                    tmp_path = tmp.name
                self._status.set(token, "transcribing")
                try:
                    transcript = self._transcribe_wav(tmp_path)
                except Exception as exc:
                    log.exception("端末ターンの文字起こしに失敗しました")
                    self._report_error("文字起こし", exc)
                    yield {"event": "error", "message": "文字起こしに失敗しました"}
                    return
                if not transcript:
                    log.info("端末ターンの文字起こし結果が空でした")
                    self._dashboard_state.add_error_notification("文字起こし", "音声を認識できませんでした。")
                    yield {"event": "error", "message": "音声を認識できませんでした"}
                    return
            yield {"event": "transcript", "text": transcript}
            log.info("端末ユーザ入力: %s", transcript)
            # ローカル録音と同じ本人確認ゲートを通す。ロック中は入力を本人確認扱いにし、
            # 合言葉一致で母艦と共有の認証状態を解除する（顔認証は母艦カメラ依存）。
            if not self._auth_coord.ensure_authenticated(transcript, token):
                if self._auth_coord.is_locked():
                    yield {"event": "error", "message": "本人確認が必要です。合言葉を入力してね。"}
                else:
                    # キーワードで解除できたが、この入力自体は本人確認用なのでエージェントへは渡さない。
                    yield {"event": "text", "delta": "本人確認しました。"}
                    yield {"event": "done", "text": "本人確認しました。"}
                return
            self._status.set(token, "thinking")
            self._dashboard_state.add_message_to_slot(
                slot_name,
                slot_provider,
                "user",
                transcript,
            )
            self._dashboard_state.set_slot_busy(slot_name, slot_provider, True)
            dashboard_message_id = self._dashboard_state.add_message_to_slot(
                slot_name,
                slot_provider,
                "assistant",
                "",
                streaming=True,
            )
            seq = 0
            full_response = ""
            try:
                target_name = slot_name if has_explicit_slot else ""
                target_provider = slot_provider if has_explicit_slot else ""
                if agent_stream is None:
                    deltas, stream_state = yield from self._terminal_agent_deltas_with_progress(
                        transcript,
                        slot_key,
                        (target_name, target_provider),
                        want_audio,
                        first_reply,
                    )
                else:
                    deltas, stream_state = iter(agent_stream), None
                deltas = iter(deltas)
                has_left_slot = self._terminal_slot_left_check(slot_key, has_explicit_slot)
                # 端末で鳴らせなかった部分があるか。あれば、返事を未読応答に回す。
                is_cut = False
                if want_audio:
                    # 応答テキストの差分と、文単位で合成したWAVを交互に返す。
                    # 利用者が別のスロットへ切り替えたら、合成をやめ、残りは下で文だけ受け取る。
                    for kind, payload in self._speech.synthesize_response_stream(_until(deltas, has_left_slot), slot_key):
                        if kind == "text":
                            chunk = str(payload)
                            if not full_response:
                                self._status.set(token, "speaking")
                            full_response += chunk
                            self._dashboard_state.append_message(dashboard_message_id, chunk)
                            yield {"event": "text", "delta": chunk}
                        elif has_left_slot():
                            is_cut = True
                        else:
                            encoded = base64.b64encode(payload).decode("ascii") if isinstance(payload, (bytes, bytearray)) else ""
                            yield {"event": "audio", "seq": seq, "format": "wav", "data": encoded}
                            seq += 1
                # テキスト出力のみの会話と、スロットを切り替えた後の残りは、TTS合成を通さず応答差分だけを返す。
                for delta in deltas:
                    if not delta:
                        continue
                    is_cut = is_cut or want_audio
                    full_response += delta
                    self._dashboard_state.append_message(dashboard_message_id, delta)
                    yield {"event": "text", "delta": delta}
                log.info("端末エージェント応答: %s", full_response[:300])
                is_deferred = bool(full_response) and is_cut
                if is_deferred:
                    # 切り替えた先から戻ったときに、ARGOS 本体と同じく、未読応答として読み上げる。
                    self._pending_slot_speech[slot_key] = full_response
                if full_response and not self._is_current_slot_key(slot_key):
                    self._dashboard_state.set_slot_unread(slot_name, slot_provider, True)
                    self._dashboard_state.add_notification(
                        f"{slot_name} 応答完了",
                        "スロットを切り替えると回答を確認できます。",
                        source="ARGOS",
                    )
                done: dict[str, object] = {"event": "done", "text": full_response}
                if is_deferred:
                    # 端末は、鳴らさなかった返事の文を「ARGOS: …」として出さない。
                    done["deferred"] = True
                yield done
                self._acknowledge_terminal_stream(stream_state)
            except RunnerSlotBusyError as exc:
                log.info("端末ターンでエージェントスロットが処理中です: %s", exc)
                yield {"event": "error", "message": "前の応答がまだ処理中です"}
            except Exception as exc:
                log.exception("端末ターンのエージェント応答取得に失敗しました")
                self._report_error("エージェント", exc)
                yield {"event": "error", "message": "エージェント応答の取得に失敗しました"}
            finally:
                self._dashboard_state.set_slot_busy(slot_name, slot_provider, False)
                self._dashboard_state.finish_message(dashboard_message_id)
                self._save_conversation_history()
        finally:
            # 全経路で母艦の状態枠を休止（待機中）へ戻す。stale世代なら無視される。
            self._status.finish(token)
            if tmp_path:
                self._remove_recording_file(tmp_path)

    def _terminal_stream_ports(self, slot_name: str, slot_provider: str) -> TerminalStreamPorts:
        """端末のストリーミングの発話に、ARGOS 本体の機能を渡す。"""
        token = self._status.current_generation()
        stt_stream = self._stt_stream

        def open_stt(on_backchannel: Callable[[str, int], None]) -> SttStreamUtterance | None:
            if stt_stream is None:
                return None
            try:
                return stt_stream.open(self._settings.audio.sample_rate, on_backchannel=on_backchannel)
            except Exception:
                log.exception("端末の発話を stt-gateway へ送り始められませんでした")
                return None

        def run_turn(transcript: str, first_reply: Callable[[], str | None] | None) -> Iterator[TurnEvent]:
            return self._terminal_process_turn(
                text=transcript, slot_name=slot_name, slot_provider=slot_provider, first_reply=first_reply
            )

        # 端末でも話している最中の画面の消灯を解除する。
        self._dashboard_state.wake_display()
        return TerminalStreamPorts(
            open_stt=open_stt,
            backchannel_audio=self._backchannel.audio_for_terminal,
            run_turn=run_turn,
            claim_turn=self._terminal_turn_ids.claim,
            show_status=lambda code: self._status.set(token, code),
            finish_status=lambda: self._status.finish(token),
            ack_timeout_seconds=self._settings.stt.gateway_ack_timeout_seconds,
        )

    def _acknowledge_terminal_stream(self, stream_state: TerminalAgentStreamState | None) -> None:
        """done送信後に再開されたRunnerジョブだけを配信済みにする。"""
        if stream_state is None or not stream_state.completed_job_id:
            return
        # 切断時はここへ到達せず、Runnerの未配信回収が完成回答を補完する。
        self._save_conversation_history()
        acknowledger = cast(RunnerDeliveryAcknowledger, self._agent)
        acknowledger.mark_delivered(stream_state.completed_job_id)

    def _terminal_agent_stream(
        self,
        prompt: str,
        slot_name: str = "",
        slot_provider: str = "",
        terminal_completion: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        """Terminal起点のRunnerジョブへ応答先を付けて差分を返す。"""
        response_target = getattr(self._agent, "response_target", None)
        if not callable(response_target):
            context = nullcontext()
        elif terminal_completion is None:
            context = response_target("terminal")
        else:
            context = response_target("terminal", terminal_completion)
        with context:
            if slot_name and slot_provider:
                yield from self._agent.ask_slot_stream(slot_name, slot_provider, prompt)
                return
            yield from self._agent.ask_stream(prompt)

    def _handle_dashboard_control(self, payload: Mapping[str, object]) -> dict[str, object]:
        """ダッシュボードからの操作をARGOS本体へ反映する。"""
        action = str(payload.get("action", ""))
        if self._handle_dashboard_audio_control(action, payload):
            return self._dashboard_audio_control_state()
        if action == "enable_microphone":
            self._set_microphone_enabled(True)
        elif action == "disable_microphone":
            self._set_microphone_enabled(False)
        elif action == "toggle_microphone":
            self._set_microphone_enabled(not self._is_microphone_enabled())
        elif action == "reset_agent_session":
            slot_name = self._agent.current_name
            slot_provider = self._agent.current_provider
            self._agent.reset_current()
            self._dashboard_state.add_notification(
                "セッションリセット",
                f"{slot_name} の次回エージェント呼び出しを新規セッションにします。",
                source="ARGOS",
            )
            return {
                "muted": self._speech.is_muted(),
                "volume": self._audio.volume,
                "session_reset": True,
                "slot": {"name": slot_name, "provider": slot_provider},
            }
        elif action == "restart_argos":
            return self._request_restart()
        elif action == "compact_agent_session":
            if not self._settings.conversation_memory.enabled:
                raise ValueError("会話履歴の引き継ぎが無効です")
            self._start_session_compaction()
            return {
                "muted": self._speech.is_muted(),
                "volume": self._audio.volume,
                "session_compaction_started": True,
            }
        else:
            raise ValueError(f"未対応の操作です: {action}")
        return self._dashboard_audio_control_state()

    def _handle_dashboard_audio_control(self, action: str, payload: Mapping[str, object]) -> bool:
        """音声関連のダッシュボード操作を反映し、処理済みか返す。"""
        if action == "mute":
            self._set_muted(True)
        elif action == "unmute":
            self._set_muted(False)
        elif action == "toggle_mute":
            self._set_muted(not self._speech.is_muted())
        elif action == "cancel_audio":
            self._cancel_active_audio()
        elif action == "set_volume":
            volume = self._audio.set_volume(int(payload.get("volume", self._audio.volume)))
            self._dashboard_state.set_audio_volume(volume)
            self._save_audio_state()
        else:
            return False
        return True

    def _dashboard_audio_control_state(self) -> dict[str, object]:
        """ダッシュボードの音声操作後に共通で返す状態を作る。"""
        return {
            "muted": self._speech.is_muted(),
            "volume": self._audio.volume,
            "microphone_enabled": self._is_microphone_enabled(),
        }

    def _handle_dashboard_event(self, payload: Mapping[str, object], response: Mapping[str, object]) -> None:
        """外部表示イベントに応じて通知音や読み上げを行う。"""
        if payload.get("type") != "notification":
            return
        if not payload.get("sound") and not payload.get("speak"):
            return
        thread = threading.Thread(target=self._announce_dashboard_notification, args=(payload,), daemon=True)
        thread.start()

    def _announce_dashboard_notification(self, payload: dict[str, object]) -> None:
        """外部通知を音と音声で知らせる。"""
        self._dashboard_state.wake_display()
        self._wait_for_notification_audio_slot()
        if payload.get("sound") and not self._settings.dry_run:
            try:
                # sound: "alarm" はタイマーなど、気づいてほしい通知のアラーム音。それ以外の真値は通知のジングル。
                rate = self._settings.voicevox.sample_rate
                sound = build_alarm_sound(rate) if payload.get("sound") == "alarm" else build_startup_chime(rate)
                self._audio.play_wav(sound)
            except Exception as exc:
                log.exception("通知音の再生に失敗しました")
                self._report_error("通知音", exc)
        if payload.get("speak"):
            title = str(payload.get("title", "")).strip()
            text = str(payload.get("text", "")).strip()
            phrase = "。".join(part for part in (title, text) if part)
            if phrase:
                self._wait_for_notification_audio_slot()
                self._speech.speak_status(phrase)

    def _wait_for_notification_audio_slot(self) -> None:
        """通知音声が他の読み上げと重ならないよう、再生中なら待つ。"""
        while not self._shutdown.is_set() and getattr(self._audio, "is_playing", False):
            time.sleep(0.2)

    def _process_recording(self) -> None:
        """録音済み WAV を STT、LLMエージェント、TTS の順に処理する。"""
        token = self._status.current_generation()
        wav_path = ""
        stream: SttStreamUtterance | None = None
        try:
            wav_path = self._recorder.stop()
            stream = self._take_utterance_stream()
            level = check_audio_level(wav_path)
            log.info("PTT録音音量: RMS=%.1f", level)
            try:
                transcript = self._transcribe_recording(wav_path, stream)
            except Exception as exc:
                log.exception("文字起こしに失敗しました")
                self._report_error("文字起こし", exc)
                return
            if not transcript:
                log.info("文字起こし結果が空でした: wav=%s RMS=%.1f", wav_path, level)
                # ロック中なら無言でも顔認証で解除を試す（PTT短押し想定）。
                if self._is_auth_locked():
                    self._auth_coord.ensure_authenticated("", token)
                    return
                self._dashboard_state.add_error_notification("文字起こし", "音声を認識できませんでした。")
                return
            if self._auth_coord.ensure_authenticated(transcript, token):
                self._greet_on_interaction()
                self._handle_transcript(transcript, stream)
        except Exception as exc:
            log.exception("音声処理に失敗しました")
            self._report_error("録音", exc)
            self._speech.speak_status(f"処理に失敗しました。{exc}")
        finally:
            if stream is not None:
                stream.close()
                self._save_stream_debug_recording(wav_path, stream, "ptt")
            else:
                # 録音の停止に失敗したときも、送りかけの発話を残さない。
                self._discard_utterance_stream()
            if wav_path:
                self._remove_recording_file(wav_path)
            self._button.mark_idle()
            self._bluetooth_button.mark_idle()
            for button in self._profile_buttons.values():
                button.mark_idle()
            self._status.finish(token)

    def _remove_recording_file(self, wav_path: str) -> None:
        """処理済みの録音ファイルを削除する。"""
        try:
            Path(wav_path).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("処理済み録音ファイルを削除できませんでした: %s: %s", wav_path, exc)

    def _transcribe_recording(self, wav_path: str, stream: SttStreamUtterance | None) -> str:
        """ストリーミングで送った発話があればその文字起こしを使い、だめならWAVで文字起こしする。"""
        if stream is not None:
            try:
                return stream.finish()
            except Exception as exc:
                log.warning("ストリーミング文字起こしに失敗したため、録音ファイルで文字起こしします: %s", exc)
                self._report_error("stt-gateway（ストリーミング）", exc)
        return self._transcribe_wav(wav_path)

    def _open_utterance_stream(self, sample_rate: int) -> SttStreamUtterance | None:
        """新しい発話のストリーミング送信を始める。使わない設定ならNoneを返す。"""
        if self._stt_stream is None:
            return None
        try:
            stream = self._stt_stream.open(
                sample_rate, on_backchannel=lambda text, _offset_ms: self._backchannel.submit(text)
            )
        except Exception:
            log.exception("stt-gateway へのストリーミング送信を始められませんでした")
            stream = None
        with self._utterance_stream_lock:
            previous, self._utterance_stream = self._utterance_stream, stream
        if previous is not None:
            previous.close()
        return stream

    def _take_utterance_stream(self) -> SttStreamUtterance | None:
        """録音中の発話のストリームを取り出す（以後、録音中の音声は渡さない）。"""
        with self._utterance_stream_lock:
            stream, self._utterance_stream = self._utterance_stream, None
        return stream

    def _discard_utterance_stream(self) -> None:
        """録音の破棄に合わせて、送りかけの発話を閉じる。"""
        stream = self._take_utterance_stream()
        if stream is not None:
            stream.close()

    def _on_wakeword_recording_audio(self, data: bytes, pre_roll: bool = False) -> None:
        """ウェイクワード検知後に録音している音声を、ストリーミングで送る。"""
        with self._utterance_stream_lock:
            stream = self._utterance_stream
        if stream is not None:
            stream.feed(data, live=not pre_roll)

    def _handle_transcript(self, transcript: str, stream: SttStreamUtterance | None) -> None:
        """文字起こし結果をエージェントへ渡す。ストリーミングの発話なら、最初の返事も使う。"""
        first_reply = self._first_reply_from(stream)
        if first_reply is None:
            self._handle_text(transcript)
        else:
            # 高速振り分けでツールが片付けたときは最初の返事を使わないので、接続を閉じられるようにする。
            self._handle_text(transcript, first_reply=first_reply, discard_first_reply=stream.close)

    def _first_reply_from(self, stream: SttStreamUtterance | None) -> Callable[[], str | None] | None:
        """ストリーミングで送った発話から、最初の返事を待って取り出す関数を返す。"""
        if stream is None or stream.failed:
            return None
        timeout = self._settings.stt.gateway_ack_timeout_seconds
        return lambda: stream.wait_ack(timeout)

    def _can_play_backchannel(self) -> bool:
        """いま相槌を鳴らしてよいか判定する（録音中で、ほかの音を鳴らしていないとき）。"""
        reason = self._backchannel_block_reason()
        if reason:
            log.info("相槌を鳴らせません: %s", reason)
            return False
        return True

    def _backchannel_block_reason(self) -> str:
        """相槌を鳴らせない理由を返す。鳴らせるときは空文字を返す。"""
        if self._settings.dry_run:
            return "dry_run"
        if self._speech.is_muted():
            return "ミュート中"
        if self._audio.is_held:
            return "他アプリの音声を優先して保留中"
        if self._audio.is_playing:
            return "ほかの音を再生中"
        if self._wakeword_awaiting_verification.is_set():
            return "呼びかけを確かめる前"
        status = self._dashboard_state.status_code()
        if status not in ("listening", "auth_listening"):
            return f"録音中ではない（status={status}）"
        return ""

    def _save_stream_debug_recording(self, wav_path: str, stream: SttStreamUtterance | None, kind: str) -> None:
        """設定されていれば、ストリーミングで送った発話の録音と相槌の記録を、調査用に残す。"""
        output_dir = self._settings.stt.gateway_debug_recording_dir
        if stream is None or not wav_path or not output_dir.strip():
            return
        summary = stream.debug_summary()
        # PTTの録音ファイルは先頭に無音を足してある。相槌の位置（送った音声の先頭から）と合わせるため。
        summary["wav_leading_silence_ms"] = round(STT_LEADING_SILENCE_SECONDS * 1000) if kind == "ptt" else 0
        save_debug_recording(output_dir, wav_path, summary, kind)

    def _prewarm_backchannel(self) -> None:
        """よく使う相槌を、起動時にバックグラウンドで合成しておく。"""
        if self._stt_stream is None or self._settings.dry_run or not self._backchannel.enabled:
            return
        threading.Thread(
            target=self._backchannel.prewarm,
            args=(
                tuple(dict.fromkeys(self._settings.stt.gateway_backchannel_phrases)),
                tuple(dict.fromkeys((
                    self._speech.current_speaker_id(),
                    self._settings.voicevox.speaker,
                    *(slot.voicevox_speaker for slot in self._settings.agent.slots if slot.voicevox_speaker is not None),
                ))),
            ),
            name="backchannel-prewarm",
            daemon=True,
        ).start()

    def _transcribe_wav(self, wav_path: str) -> str:
        """stt-gatewayを優先し、未設定または失敗時はfaster-whisperで文字起こしする。

        faster-whisperが未導入なら、試さずに飛ばし、使えない理由をまとめたエラーにする
        （呼び出し元がエラー通知を出し、読み上げる）。
        """
        gateway_error: Exception | None = None
        if self._settings.stt.gateway_url.strip():
            try:
                return self._stt.transcribe(wav_path)
            except Exception as exc:
                gateway_error = exc
                log.exception("stt-gatewayに失敗しました")
        if not getattr(self._local_stt, "available", True):
            reason = f"stt-gatewayに失敗しました({gateway_error})" if gateway_error else "stt-gatewayが未設定です"
            raise RuntimeError(f"{reason}。ローカルのfaster-whisperも未導入のため、音声を認識できません。") from gateway_error
        if gateway_error is not None:
            log.info("faster-whisperへフォールバックします")
            self._report_error("stt-gateway", gateway_error)
        return self._local_stt.transcribe(wav_path)

    def _handle_text(
        self,
        text: str,
        *,
        first_reply: Callable[[], str | None] | None = None,
        discard_first_reply: Callable[[], None] | None = None,
    ) -> None:
        """テキストをLLMエージェントに送り、応答を読み上げる。

        first_reply は、待機中の開始メッセージに使う最初の返事を返す関数（stt-gateway の ack）。
        高速振り分けが有効なら、先にツールで片付くか確かめる（片付いたらエージェントは呼ばない）。
        """
        log.info("ユーザ発話: %s", text)
        slot_name = self._agent.current_name
        slot_provider = self._agent.current_provider
        slot_key = _app_slot_key(slot_name, slot_provider)
        handle_generation = self._current_cancel_generation()
        self._dashboard_state.add_message("user", text)
        if self._route_with_tools(text, handle_generation, discard_first_reply):
            return
        self._dashboard_state.set_slot_busy(slot_name, slot_provider, True)
        self._status.set(handle_generation, "thinking")
        announcer = self._start_agent_progress(text, slot_key, first_reply)
        # 最初の返事を読み上げたときだけ、本回答が受け止めを繰り返さないよう補足を付ける。
        # ダッシュボードと会話の記録には、補足のない元の発話を残す。
        prompt = text
        if announcer is not None and announcer.used_first_reply:
            prompt = _prompt_after_first_reply(text)
        prompt = self._with_local_turns(prompt)
        dashboard_message_id = self._dashboard_state.add_message("assistant", "", streaming=True)
        try:
            response = self._speech.speak_response_stream(
                self._stop_progress_on_first_delta(self._agent.ask_stream(prompt), announcer),
                dashboard_message_id=dashboard_message_id,
                slot_key=slot_key,
            )
            log.info("エージェント応答: %s", response[:300])
            if response and not self._is_current_slot_key(slot_key):
                self._pending_slot_speech[slot_key] = response
                self._dashboard_state.set_slot_unread(slot_name, slot_provider, True)
                self._dashboard_state.add_notification(f"{slot_name} 応答完了", "スロットを切り替えると読み上げます。", source="ARGOS")
        except RunnerSlotBusyError as exc:
            log.info("エージェントスロットが処理中です: %s", exc)
            self._speech.speak_status("前の応答がまだ処理中だよ。少し待ってね。")
        except Exception as exc:
            log.exception("エージェント応答の取得に失敗しました")
            self._report_error("エージェント", exc)
            exc_msg = str(exc).lower()
            if "rate limit" in exc_msg or "quota" in exc_msg or "limit" in exc_msg:
                self._speech.speak_status("リミット制限に達しました。")
            else:
                self._speech.speak_status("エージェントの応答取得に失敗しました。")
        finally:
            self._dashboard_state.set_slot_busy(slot_name, slot_provider, False)
            self._dashboard_state.finish_message(dashboard_message_id)
            self._save_conversation_history()
            if announcer is not None:
                announcer.stop()
            self._status.finish(handle_generation)

    def _route_with_tools(
        self, text: str, generation: int, discard_first_reply: Callable[[], None] | None
    ) -> bool:
        """高速振り分けでツールが片付けたら True を返す。それ以外は False（エージェントへ渡す）。

        shadow モードでは判断を別スレッドで記録するだけで、必ず False を返す（待たせない）。
        エージェントは振り分けを知らないので、失敗したときは何も付けずにそのまま渡す。
        """
        router = self._fast_router
        if router is None:
            return False
        if self._settings.router.mode != "active":
            threading.Thread(target=self._log_shadow_route, args=(text,), name="router-shadow", daemon=True).start()
            return False
        decision = router.decide(text)
        log.info("振り分け: %s → %s %s (%.0fms, %s)", text, decision.tool or "エージェント",
                 json.dumps(decision.args, ensure_ascii=False), decision.elapsed_ms, decision.reason)
        if decision.tool is None:
            return False
        try:
            spec = router.spec(decision.tool)
        except ToolError:
            return False
        if spec.safety != "display":
            # 確認が必要なツール（ナビ開始など）は、確認の流れができるまでエージェントへ渡す。
            log.info("確認が必要なツールのため、エージェントへ渡します: %s", spec.name)
            return False
        self._status.set(generation, "thinking")
        try:
            result = self._tool_registry.run(spec.name, decision.args)
        except ToolError as exc:
            log.warning("ツールを実行できませんでした: %s: %s", spec.name, exc)
            return False
        if not result.ok:
            log.warning("ツールが失敗したため、エージェントへ渡します: %s %s", spec.name, result.stderr[-300:])
            return False
        if discard_first_reply is not None:
            discard_first_reply()
        self._dashboard_state.add_message("assistant", result.reply)
        with self._local_turns_lock:
            self._local_turns.append((datetime.datetime.now(), text, result.reply))
            del self._local_turns[: -max(1, self._settings.router.history_limit)]
        self._save_conversation_history()
        self._speech.speak_status(result.reply)
        self._status.finish(generation)
        return True

    def _log_shadow_route(self, text: str) -> None:
        """様子見モード：振り分けの判断だけをログに残す（実行しない）。"""
        router = self._fast_router
        if router is None:
            return
        decision = router.decide(text)
        log.info("振り分け（様子見）: %s → %s %s (%.0fms, %s)", text, decision.tool or "エージェント",
                 json.dumps(decision.args, ensure_ascii=False), decision.elapsed_ms, decision.reason)

    def _with_local_turns(self, prompt: str) -> str:
        """ARGOSだけで済ませた会話があれば、時刻付きの会話履歴として依頼の前に付ける。

        エージェントはその会話を知らないため。付けたら空にする（次の依頼へは持ち越さない）。
        """
        if self._settings.router.history_limit <= 0:
            return prompt
        with self._local_turns_lock:
            turns, self._local_turns = self._local_turns, []
        if not turns:
            return prompt
        return _format_local_turns(turns, datetime.datetime.now()) + prompt

    def _save_conversation_history(self) -> None:
        """有効時だけ現在の全スロット表示履歴を永続化する。"""
        try:
            self._conversation_store.save_histories(self._dashboard_state.export_histories())
        except OSError:
            log.exception("会話表示履歴を保存できませんでした")

    def _start_session_compaction(self) -> None:
        """現在スロットの履歴要約と新規セッション準備をバックグラウンドで始める。"""
        slot_name = self._agent.current_name
        slot_provider = self._agent.current_provider
        messages = self._dashboard_state.slot_messages(slot_name, slot_provider)
        if not messages:
            raise ValueError("引き継ぐ会話履歴がありません")

        def compact() -> None:
            """現在履歴を要約し、次回だけ注入する状態でセッションをリセットする。"""
            self._dashboard_state.set_slot_busy(slot_name, slot_provider, True)
            try:
                history = "\n".join(
                    f"{'ユーザー' if item.get('role') == 'user' else 'アシスタント'}: {item.get('text', '')}"
                    for item in messages
                )
                prompt = (
                    "次の会話履歴を、新しいセッションへ引き継ぐために簡潔に要約してください。"
                    "確定事項、未完了の作業、重要な固有名詞やパスを優先し、推測は加えないでください。"
                    "要約本文だけを返してください。\n\n"
                    f"{history}"
                )
                summary = self._agent.ask(prompt).strip()
                save_memory = getattr(self._agent, "save_resume_memory", None)
                if not summary or not callable(save_memory):
                    raise RuntimeError("引き継ぎ要約を保存できませんでした")
                save_memory(summary)
                self._agent.reset_current()
                self._dashboard_state.add_notification(
                    "会話を引き継ぎ",
                    f"{slot_name} の要約を保存し、新しいセッションを準備しました。",
                    source="ARGOS",
                )
            except Exception as exc:
                log.exception("会話履歴の引き継ぎに失敗しました")
                self._report_error("会話引き継ぎ", exc)
            finally:
                self._dashboard_state.set_slot_busy(slot_name, slot_provider, False)

        threading.Thread(target=compact, name="conversation-compaction", daemon=True).start()

    def _start_agent_progress(
        self,
        user_text: str = "",
        slot_key: str = "",
        first_reply: Callable[[], str | None] | None = None,
    ) -> AgentProgressAnnouncer | None:
        """設定に応じてエージェント待機中の進捗音声を開始する。"""
        if not self._settings.agent_progress.voice:
            return None
        def speak_if_current(text: str) -> None:
            """現在スロットの待機通知だけ読み上げる。"""
            if not slot_key or self._is_current_slot_key(slot_key):
                self._speech.speak_status(text)
        announcer = AgentProgressAnnouncer(
            speak_status=speak_if_current,
            first_delay_seconds=self._settings.agent_progress.first_delay_seconds,
            interval_seconds=self._settings.agent_progress.interval_seconds,
            user_text=user_text,
            acknowledgement=self._acknowledgement,
            start_phrases=self._settings.agent_progress.start_phrases,
            wait_phrases=self._settings.agent_progress.wait_phrases,
            first_reply=first_reply,
        )
        announcer.start()
        return announcer

    # 旧名の後方互換エイリアス。
    _start_codex_progress = _start_agent_progress

    def _stop_progress_on_first_delta(
        self,
        deltas: Iterable[str],
        announcer: AgentProgressAnnouncer | None,
    ) -> Iterable[str]:
        """エージェント本文が届いた時点で進捗音声を止める。"""
        stopped = False
        for delta in deltas:
            if not stopped and announcer is not None:
                announcer.stop()
                stopped = True
            yield delta

    def _report_error(self, source: str, exc: Exception) -> None:
        """内部エラーをダッシュボードへ短い通知として表示する。"""
        text = str(exc).strip() or exc.__class__.__name__
        self._status.set_display("error")
        self._dashboard_state.add_error_notification(source, text[:300])

    def _set_muted(self, muted: bool) -> None:
        """ダッシュボード操作による読み上げミュート状態を更新する。"""
        changed = self._speech.set_muted(muted)
        self._dashboard_state.set_audio_muted(muted)
        self._save_audio_state()
        if muted:
            if self._dashboard_state.status_code() == "speaking":
                self._set_ready_or_locked()
            if changed:
                self._dashboard_state.add_notification("ミュート", "読み上げを一時停止しました。", source="ARGOS")
            return
        if changed:
            self._dashboard_state.add_notification("ミュート解除", "読み上げを再開します。", source="ARGOS")

    def _set_microphone_enabled(self, enabled: bool) -> None:
        """ダッシュボード操作によるマイク受付状態を更新する。"""
        changed = self._microphone_enabled != enabled
        self._microphone_enabled = enabled
        if not enabled:
            self._recorder.cancel()
            self._discard_utterance_stream()
            self._wakeword_recording.clear()
            self._wakeword_ptt_hold.clear()
            self._set_ready_or_locked()
        self._dashboard_state.set_microphone_enabled(enabled)
        if changed:
            title = "マイクON" if enabled else "マイクOFF"
            message = "マイク入力を受け付けます。" if enabled else "マイク入力を停止しました。"
            self._dashboard_state.add_notification(title, message, source="ARGOS")

    def _is_microphone_enabled(self) -> bool:
        """マイク入力を受け付ける状態ならTrueを返す。"""
        return self._microphone_enabled

    def _save_audio_state(self) -> None:
        """現在の読み上げ音量とミュート状態を保存する。"""
        try:
            self._audio_state.save(self._audio.volume, self._speech.is_muted())
        except OSError as exc:
            log.exception("音声状態の保存に失敗しました")
            self._report_error("音声状態保存", exc)

    def _is_current_slot_key(self, slot_key: str) -> bool:
        """指定スロットが現在表示中ならTrueを返す。"""
        return slot_key == _app_slot_key(self._agent.current_name, self._agent.current_provider)

    def _take_pending_slot_response(self) -> str:
        """現在スロットの未読応答を取り出し、未読表示を解除する。なければ空文字を返す。"""
        slot_key = _app_slot_key(self._agent.current_name, self._agent.current_provider)
        response = self._pending_slot_speech.pop(slot_key, "")
        if response:
            self._dashboard_state.set_slot_unread(self._agent.current_name, self._agent.current_provider, False)
        return response

    def _play_notice(self, wav_data: bytes, text: str = "") -> bool:
        """通知の音声を、最後に音声で操作された端末で鳴らす。

        端末へ送ったときは再生の完了を待たない。端末がつながっていなければ鳴らさない
        （利用者が母艦の前にいないため。通知欄には残る）。どちらも読み直しはしないのでTrueを返す。
        """
        if not self._speech_route.is_terminal():
            return self._speech.play_notice_audio(wav_data, text)
        if self._terminal_notices.publish(_notice_event(text, wav_data)) == 0:
            log.info("端末が通知ストリームにつながっていないため、通知を鳴らしません: %s", text)
        return True

    def _start_pending_slot_response(self) -> None:
        """現在スロットの未読応答を、PTT処理を塞がないよう別スレッドで読み上げる。"""
        if self._speech_route.is_terminal():
            self._send_pending_slot_response_to_terminal()
            return
        slot_key = _app_slot_key(self._agent.current_name, self._agent.current_provider)
        response = self._take_pending_slot_response()
        if response:
            self._pending_speech_thread = threading.Thread(
                target=self._speak_pending_slot_response,
                args=(response, slot_key),
                daemon=True,
            )
            self._pending_speech_thread.start()

    def _send_pending_slot_response_to_terminal(self) -> None:
        """現在スロットの未読応答を、端末の通知ストリームへ送る。

        端末がつながっていなければ、未読のまま残す（そのスロットへ切り替えたときに読む）。
        """
        if not self._terminal_notices.has_listeners():
            self._dashboard_state.set_slot_unread(self._agent.current_name, self._agent.current_provider, True)
            return
        slot_key = _app_slot_key(self._agent.current_name, self._agent.current_provider)
        response = self._take_pending_slot_response()
        if response:
            self._pending_speech_thread = threading.Thread(
                target=self._publish_response_to_terminal,
                args=(response, slot_key),
                daemon=True,
            )
            self._pending_speech_thread.start()

    def _publish_response_to_terminal(self, response: str, slot_key: str) -> None:
        """応答を文ごとに合成し、通知として端末へ送る。最初の知らせだけに応答の全文を付ける。

        ミュート中は端末でも鳴らさないため、合成せずに送らない（応答は画面の履歴に残る）。
        """
        if self._speech.is_muted():
            log.info("ミュート中のため、未読応答を端末へ送りません")
            return
        text = response
        for kind, payload in self._speech.synthesize_response_stream([response], slot_key):
            if kind == "audio" and isinstance(payload, (bytes, bytearray)):
                self._terminal_notices.publish(_notice_event(text, bytes(payload)))
                text = ""

    def _speak_pending_slot_response(self, response: str, slot_key: str) -> None:
        """未読応答を通常応答と同じチャンク分割とキャンセル制御で読み上げる。"""
        token = self._status.current_generation()
        try:
            self._speech.speak_response_stream([response], slot_key=slot_key)
        finally:
            self._status.finish(token)

    def _post_android_notice(self, notice: AndroidNotice) -> None:
        """Androidのアプリ通知を、外部の通知として通知欄へ出す（読み上げは通知の読み上げに任せる）。"""
        self._dashboard_state.add_notification(
            notice["title"],
            notice["text"],
            notice["source"],
            speech=NotificationSpeech(title=notice["speech_title"], text=notice["speech_text"]),
        )

    def _is_auth_locked(self) -> bool:
        """本人確認が必要なロック状態ならTrueを返す。"""
        return self._auth_coord.is_locked()

    def _is_speech_busy(self) -> bool:
        """発話・録音・文字起こし・継続受付・本人確認の最中なら、通知の読み上げを待たせるためTrueを返す。

        ARGOSが話している最中かは、画面の状態表示だけでなく、話す処理自身の数え上げでも確かめる
        （別のスロットの処理が状態表示を書き換えても、応答の文と文のすき間に、割り込まないため）。
        """
        playing = bool(getattr(self._audio, "is_playing", False))
        return playing or self._speech.is_active() or self._dashboard_state.status_code() in BUSY_STATUS_CODES

    def _is_completion_pending(self, slot_name: str) -> bool:
        """応答完了の通知を読み上げてよいか。そのスロットが今のスロットでなく、未読の応答が残っていればTrue。

        切り替えて応答を聞いたあとや、今のスロットの応答なら、完了を知らせる意味がないのでFalseを返す。
        """
        return slot_name != self._agent.current_name and self._dashboard_state.has_unread_slot(slot_name)

    def _is_conversation_active(self) -> bool:
        """いまの会話が続いているか。エージェントが作業中（考え中）の無音の時間も含む。"""
        return self._is_speech_busy() or self._dashboard_state.status_code() in CONVERSATION_STATUS_CODES

    @property
    def restart_requested(self) -> bool:
        """ダッシュボードから再起動を求められて止まったならTrueを返す。"""
        return self._restart_requested

    def _request_restart(self) -> dict[str, object]:
        """ARGOS本体を止めて、systemdに起動し直してもらう。

        応答を返してから止まるよう、少し待ってから停止する。止まったあと、`main` が
        RESTART_EXIT_CODE で終わり、systemd（Restart=on-failure）が起動し直す。
        エージェントランナーなど、別のサービスは止めない。
        """
        if self._settings.dry_run:
            raise ValueError("dry-runでは再起動できません")
        log.info("ダッシュボードから再起動を求められました")
        self._restart_requested = True
        timer = threading.Timer(self._restart_delay_seconds, self._stop_components)
        timer.daemon = True
        timer.start()
        return {"restarting": True}

    def _handle_signal(self, signum: int, _frame: object) -> None:
        """終了シグナルを受けて停止する。"""
        log.info("終了シグナルを受信しました: %s", signum)
        self._stop_components()

    def _stop_components(self) -> None:
        """動いている部品を止めて、メインループを終わらせる。"""
        self._shutdown.set()
        if self._greeting is not None:
            self._greeting.mark_active()
        self._recorder.cancel()
        self._discard_utterance_stream()
        with self._volume_save_lock:
            pending_volume_save = self._volume_save_timer
            self._volume_save_timer = None
        if pending_volume_save is not None and pending_volume_save.is_alive():
            # 保存待ちの音量を、終了前に書き込んでおく。
            pending_volume_save.cancel()
            self._save_audio_state()
        if self._wakeword_listener is not None:
            self._wakeword_listener.stop()
        if self._audio_input_stream is not None:
            self._audio_input_stream.stop()
        if self._audio_priority is not None:
            self._audio_priority.stop()
        self._android_notice.stop()
        self._notice_speaker.stop()
        self._cancel_active_audio()
        self._auth_coord.stop_warning()
        if self._dashboard_server is not None:
            self._dashboard_server.stop()


def _notice_event(text: str, wav_data: bytes) -> dict[str, object]:
    """端末の通知ストリームへ送る知らせを作る。"""
    return {"event": "notice", "text": text, "format": "wav", "data": base64.b64encode(wav_data).decode("ascii")}


def _until(items: Iterator[str], should_stop: Callable[[], bool]) -> Iterator[str]:
    """should_stop が真になるまで items を渡す。止めた後の残りは items から続けて取り出せる。"""
    while not should_stop():
        try:
            yield next(items)
        except StopIteration:
            return


class _TerminalGateway:
    """PiZero端末API（Terminal API）をDashboardServerへ渡すためのファサード。

    DashboardServerがARGOS本体の内部実装へ直接依存しないよう、端末向けの
    3操作（スロット一覧・スロット巡回・ターン処理）だけを公開する。
    """

    def __init__(self, app: "ArgosApp") -> None:
        """委譲先のARGOS本体を保持する。"""
        self._app = app
        from argos.services.agent.console.registry import ConsoleRegistry

        self._console = ConsoleRegistry(app._settings)

    def list_slots(self) -> dict[str, object]:
        """エージェントスロット一覧と現在スロットを返す。"""
        payload = self._app._terminal_list_slots()
        for slot in cast(list[dict[str, object]], payload["slots"]):
            slot["execution_mode"] = self._console.execution_mode(str(slot["name"]), str(slot["provider"]))
        return payload

    def console_request(self, command: ConsoleCommand) -> ConsoleResponse:
        """型付きの端末搬送操作を登録簿へ委譲する。"""
        if self._app._auth_coord.is_locked():
            raise RuntimeError("本人確認が必要です。ARGOSの音声入力で本人確認してください")
        return self._console.execute(command)

    def close_console(self) -> None:
        """サーバー終了時にattachクライアントだけを回収する。"""
        self._console.close()

    def next_slot(self) -> dict[str, object]:
        """次のエージェントスロットへ巡回切替し、切替後の状態を返す。"""
        return self._app._terminal_next_slot()

    def previous_slot(self) -> dict[str, object]:
        """前のエージェントスロットへ巡回切替し、切替後の状態を返す。"""
        return self._app._terminal_previous_slot()

    def use_terminal_speech(self) -> None:
        """通知を受け取れる端末で音声の操作があった。以後、ARGOSから鳴らす音を端末へ送る。"""
        self._app._speech_route.use_terminal()

    def subscribe_notices(self) -> queue.Queue[dict[str, object]]:
        """端末の通知ストリームを1本つなぎ、知らせの受け口を返す。"""
        return self._app._terminal_notices.subscribe()

    def unsubscribe_notices(self, listener: queue.Queue[dict[str, object]]) -> None:
        """端末の通知ストリームを外す。"""
        self._app._terminal_notices.unsubscribe(listener)

    def switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[dict[str, object]]:
        """次か前のスロットへ切り替え、案内と未読応答を端末向けのイベントで返す。"""
        return self._app._terminal_switch_slot_events(is_next, want_audio)

    def select_slot(self, name: str, provider: str) -> dict[str, object]:
        """指定されたエージェントスロットへ切り替え、切替後の状態を返す。

        結果を音で受け取らない呼び出し元（ほかの ARGOS など）なので、未読応答はどこでも鳴らさない。
        選んだ側が履歴で応答を見るため、未読の印は消す。
        """
        listing = self._app._terminal_select_slot(name, provider, speaks_on_terminal=True)
        self._app._take_pending_slot_response()
        return listing

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[dict[str, object]]:
        """指定スロットへ切り替え、未読応答を選んだ画面向けのイベントで返す。"""
        return self._app._terminal_select_slot_events(name, provider, want_audio)

    def slot_history(self, name: str, provider: str) -> dict[str, object]:
        """指定スロットの会話履歴を返す。"""
        return self._app._terminal_slot_history(name, provider)

    def progress_audio(self, asset_id: str) -> bytes | None:
        """ブラウザがURL参照した進捗音声を返す。"""
        return self._app._terminal_progress_audio(asset_id)

    def open_stream_turn(
        self, turn_id: str, slot: tuple[str, str], send_event: Callable[[TurnEvent], object]
    ) -> TerminalStreamTurn:
        """端末のストリーミングの発話を作る。slot は (name, provider)、省略は空文字。"""
        slot_name, slot_provider = slot
        return TerminalStreamTurn(self._app._terminal_stream_ports(slot_name, slot_provider), turn_id, send_event)

    def claim_turn_id(self, turn_id: str) -> bool:
        """送り直しの発話 ID を受け取り済みにする。受け取り済みならFalseを返す。"""
        return self._app._terminal_turn_ids.claim(turn_id)

    def process_turn(
        self,
        wav_bytes: bytes | None = None,
        *,
        text: str | None = None,
        want_audio: bool = True,
        slot_name: str = "",
        slot_provider: str = "",
    ) -> Iterator[dict[str, object]]:
        """録音WAVまたはテキストを処理し、SSE用イベントを順に生成する。

        ``text`` を渡すとSTTをスキップしてそのままエージェントへ入力する。
        ``want_audio`` が False のときはTTS合成を省き、応答テキストのみ返す。
        """
        return self._app._terminal_process_turn(
            wav_bytes,
            text=text,
            want_audio=want_audio,
            slot_name=slot_name,
            slot_provider=slot_provider,
        )

    def observe_turn(self, text: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[dict[str, object]]:
        """端末に送信済みの回答を既存の履歴・読み上げ経路へ接続する。"""
        name = slot_name or self._app._agent.current_name
        provider = slot_provider or self._app._agent.current_provider
        with self._console.observation(name, provider) as is_owner:
            if not is_owner:
                # 同じスロットを開いたほかの画面が回収中。回答はその画面の処理で履歴に残る。
                log.info("端末からの送信はほかの画面が回収中のため見送ります: %s", name)
                return
            source = ObservedTerminalInput(text, self._console.observe(name, provider))
            yield from self._app._terminal_process_turn(text=source, want_audio=want_audio, slot_name=name, slot_provider=provider)

    def background_turn(self, event_id: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[dict[str, object]]:
        """子の完了通知はスロットの入力状態や親ターンのロックを変更しない。"""
        if self._app._auth_coord.is_locked():
            yield {"event":"error", "message":"本人確認が必要です"}
            return
        try:
            with self._console.background(slot_name, slot_provider, event_id) as answer:
                text = background_text(answer)
                message_id = "subagent-" + event_id
                existing = self._app._dashboard_state.slot_messages(slot_name, slot_provider)
                if not any(item.get("id") == message_id for item in existing):
                    self._app._dashboard_state.merge_slot_messages(slot_name, slot_provider, [{
                        "id":message_id, "role":"assistant", "text":text,
                        "streaming":False, "created_at":"",
                    }])
                self._app._save_conversation_history()
                if want_audio:
                    for kind, payload in self._app._speech.synthesize_response_stream([text], _app_slot_key(slot_name, slot_provider)):
                        if kind == "text":
                            yield {"event":"text", "delta":str(payload)}
                        elif isinstance(payload, bytes):
                            yield {"event":"audio", "format":"wav", "data":base64.b64encode(payload).decode("ascii")}
                else:
                    yield {"event":"text", "delta":text}
                yield {"event":"done", "text":text}
        except (OSError, ValueError, RuntimeError):
            log.exception("子エージェント回答の回収に失敗しました")
            yield {"event":"error", "message":"子エージェント回答を回収できませんでした"}


def _build_android_notice_watcher(
    settings: Settings, post: Callable[[AndroidNotice], None]
) -> AndroidNoticeWatcher:
    """設定から、Androidのアプリ通知の見張りを作る。OllamaのURLがなければ要約しない。"""
    summarizer = None
    if settings.android_notice.ollama_url:
        summarizer = OllamaSummarizer(
            OllamaEndpoint(
                url=settings.android_notice.ollama_url,
                model=settings.android_notice.ollama_model,
                timeout_seconds=settings.android_notice.summary_timeout_seconds,
            ),
            max_chars=settings.android_notice.summarize_min_chars,
        ).summarize
    return AndroidNoticeWatcher(
        enabled=settings.android_notice.enabled and not settings.dry_run,
        selection=NoticeSelection(
            apps=parse_apps(settings.android_notice.apps_json),
            mute_rules=parse_mute_rules(settings.android_notice.mute_json),
        ),
        post=post,
        polling=NoticePolling(interval_seconds=settings.android_notice.interval_seconds),
        summary=NoticeSummary(summarize=summarizer, min_chars=settings.android_notice.summarize_min_chars),
    )


def _uses_stt_stream(settings: Settings) -> bool:
    """stt-gateway の /stream で、録音しながら送る設定ならTrueを返す。"""
    return settings.stt.gateway_stream and bool(settings.stt.gateway_url.strip()) and not settings.dry_run


def _app_slot_key(name: str, provider: str) -> str:
    """アプリ内部で使うスロットキーを作る。"""
    return f"{provider}\0{name}"
