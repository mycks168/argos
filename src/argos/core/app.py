"""ARGOS のメイン制御。"""

from __future__ import annotations

import base64
import datetime
import json
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from argos.config.ollama_endpoint import OllamaEndpoint
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.core.agent_progress import (
    AgentProgressAnnouncer,
    ProgressOpening,
    ProgressPhrases,
    ProgressTiming,
)
from argos.core.agent_prompt import format_local_turns, prompt_after_first_reply
from argos.core.android_notice_watcher import (
    AndroidNotice,
    AndroidNoticeWatcher,
    NoticePolling,
    NoticeSelection,
    NoticeSummary,
)
from argos.core.app_components import (
    UtteranceRecorder,
    app_slot_key,
    audio_input_devices,
    build_addressing_judge,
    build_audio_input_stream,
    build_audio_player,
    build_audio_priority,
    build_auth_gate,
    build_conversation_store,
    build_dashboard_server_config,
    build_fast_router,
    build_kokoro,
    build_lcd_display,
    build_local_stt,
    build_recorder,
    build_stt_gateway,
    build_stt_stream,
    build_tool_registry,
    build_tts_cache,
    build_voicevox,
    input_profiles_with_legacy_knob,
    voicevox_speakers_by_slot_key,
)
from argos.core.auth_coordinator import AuthChecks, AuthCoordinator, AuthOutputs
from argos.core.backchannel_player import BackchannelPlayer, BackchannelVoice
from argos.core.input_handlers import InputActions, ProfileInputs, VolumeSaveDebouncer
from argos.core.notice_speaker import (
    BUSY_STATUS_CODES,
    CONVERSATION_STATUS_CODES,
    NoticeGate,
    NoticePolicy,
    NoticeSpeaker,
    NoticeVoice,
)
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.periodic_monitor import PeriodicMonitor
from argos.core.runner_delivery import (
    DeliveryPorts,
    RunnerDeliveryMonitor,
    RunnerJobSource,
    RunnerResultDelivery,
    matches_reply_generation,
)
from argos.core.slot_announcer import SlotAnnouncer
from argos.core.slot_lookup import previous_cycle_slot, slot_model, usage_provider
from argos.core.speech_controller import SpeechController, SpeechOutputs
from argos.core.speech_route import SpeechRoute, TerminalNoticeHub
from argos.core.speech_synthesis import SlotVoices, SpeechSynthesizer, TtsEngines
from argos.core.status_controller import StatusController
from argos.core.status_monitors import AgentUsageMonitor, DeviceStatusMonitor
from argos.core.terminal_agent_stream import ProgressAudioStore
from argos.core.terminal_gateway import GatewayParts, GatewayServices, TerminalGateway
from argos.core.terminal_slots import SlotSwitchHooks, SlotSwitchParts, TerminalSlots
from argos.core.terminal_turn import (
    TerminalTurnHooks,
    TerminalTurnParts,
    TerminalTurnRunner,
)
from argos.core.terminal_turn_ids import TerminalTurnIds
from argos.core.utterance_flags import UtteranceFlags
from argos.core.wakeword_flow import WakewordFlow, WakewordHooks, WakewordParts
from argos.hardware.bluetooth_media import BluetoothMediaInput, MediaButtonHandlers
from argos.hardware.button import ButtonPtt, PttHandlers
from argos.hardware.gpio import GpioPttInput
from argos.hardware.input_profiles import matches_device
from argos.hardware.recording import (
    STT_LEADING_SILENCE_SECONDS,
    check_audio_level,
    cleanup_stale_recordings,
)
from argos.router.tool_spec import ToolError
from argos.services.acknowledgement.selector import AcknowledgementSelector
from argos.services.agent import create_agent_client
from argos.services.agent.runner.client import RunnerSlotBusyError
from argos.services.agent.usage import AgentUsageProvider
from argos.services.android_notice.rules import parse_apps, parse_mute_rules
from argos.services.android_notice.summarizer import OllamaSummarizer
from argos.services.audio.volume_state import AudioStateStore
from argos.services.auth.face_auth import FaceAuthVerifier
from argos.services.auth.security_alert import SecurityAlertDispatcher
from argos.services.bluetooth.chime import (
    BluetoothConnectionChime,
    build_bluetooth_chime,
)
from argos.services.dashboard.dashboard_models import NotificationSpeech
from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
)
from argos.services.dashboard.state import DashboardState
from argos.services.greeting import GreetingManager
from argos.services.notice_speech import PhraseStore
from argos.services.startup import build_alarm_sound, build_startup_chime
from argos.services.stt.debug_recording import save_debug_recording
from argos.services.stt.stream import SttStreamUtterance
from argos.services.tts.filter import TtsFilterClient

log = logging.getLogger(__name__)


# 再起動を求められてから止まるまでの秒数。ダッシュボードへ応答を返す時間を残す。
RESTART_DELAY_SECONDS = 0.5


class ArgosApp:
    """PTT 録音からLLMエージェント応答の読み上げまでを束ねる。"""

    def __init__(self, settings: Settings) -> None:
        """設定から部品を作り、部品どうしをつなぐ。"""
        self._settings = settings
        self._shutdown = threading.Event()
        self._restart_requested = False
        cleanup_stale_recordings()
        self._init_recognition(settings)
        self._init_audio_output(settings)
        self._init_dashboard(settings)
        self._init_auth_and_buttons(settings)
        self._init_speech(settings)
        self._init_notices(settings)
        self._init_runtime_state(settings)
        self._init_terminal(settings)

    def _init_recognition(self, settings: Settings) -> None:
        """録音・文字起こし・高速振り分け・エージェントを作る。"""
        audio_devices = audio_input_devices(settings)
        self._audio_input_stream = build_audio_input_stream(settings, audio_devices)
        self._recorder: UtteranceRecorder = build_recorder(settings, audio_devices, self._audio_input_stream)
        self._stt = build_stt_gateway(settings)
        self._stt_stream = build_stt_stream(settings)
        self._utterance_stream: SttStreamUtterance | None = None
        self._utterance_stream_lock = threading.Lock()
        self._tool_registry = build_tool_registry(settings)
        self._fast_router = build_fast_router(settings, self._tool_registry)
        # ARGOSだけで済ませた会話（時刻, 発話, 返事）。次にエージェントへ頼むとき、会話履歴として付ける。
        self._local_turns: list[tuple[datetime.datetime, str, str]] = []
        self._local_turns_lock = threading.Lock()
        self._local_stt = build_local_stt(settings)
        self._agent = create_agent_client(settings)
        self._agent_usage = AgentUsageProvider(
            settings.agent_usage.commands, settings.agent_usage.command_timeout_seconds
        )
        self._pending_slot_speech = PendingSlotSpeech()
        self._addressing_judge = build_addressing_judge(settings)

    def _init_audio_output(self, settings: Settings) -> None:
        """音声合成の手段と、再生器・LCD を作る。"""
        self._tts_filter = TtsFilterClient(settings.tts.filter_url, settings.tts.filter_token)
        self._acknowledgement = AcknowledgementSelector()
        self._voicevox = build_voicevox(settings)
        self._kokoro = build_kokoro(settings)
        self._tts_cache = build_tts_cache(settings)
        self._audio_state = AudioStateStore(settings.audio.state_path)
        self._saved_audio_state = self._audio_state.load()
        self._audio = build_audio_player(settings, self._saved_audio_state)
        self._audio_priority = build_audio_priority(settings, self._audio)
        self._lcd = build_lcd_display(settings)

    def _init_dashboard(self, settings: Settings) -> None:
        """ダッシュボードの表示状態・会話の履歴・サーバーを作り、保存してある状態を戻す。"""
        self._dashboard_state = DashboardState(max_messages=settings.conversation_history.max_messages)
        self._conversation_store = build_conversation_store(settings)
        self._dashboard_state.set_audio_volume(self._audio.volume)
        self._dashboard_state.set_conversation_memory_enabled(settings.conversation_memory.enabled)
        self._dashboard_state.set_slots(
            [(slot.name, slot.provider, resolve_agent_slot_model(settings, slot)) for slot in settings.agent.slots]
        )
        self._dashboard_state.restore_histories(self._conversation_store.load_histories())
        self._agent_usage_monitor = AgentUsageMonitor(self._agent_usage, self._dashboard_state)
        self._device_status = DeviceStatusMonitor(self._dashboard_state)
        self._runner_delivery = RunnerResultDelivery(
            DeliveryPorts(
                dashboard=self._dashboard_state,
                pending=self._pending_slot_speech,
                is_current_slot_key=self._is_current_slot_key,
                start_pending_response=self._start_pending_slot_response,
                save_history=self._save_conversation_history,
                save_history_strict=lambda: self._conversation_store.save_histories(
                    self._dashboard_state.export_histories()
                ),
            ),
            lambda name, provider, generation: matches_reply_generation(settings, name, provider, generation),
        )
        self._progress_audio = ProgressAudioStore()
        # 端末の発話のうち、エージェントへ渡したもの。送り直しで二重に渡さないため。
        self._terminal_turn_ids = TerminalTurnIds()
        self._sync_agent_display()

    def _init_auth_and_buttons(self, settings: Settings) -> None:
        """本人確認と、本体・Bluetooth の PTT ボタンを作る。"""
        self._greeting = GreetingManager(settings.greeting.state_path) if settings.greeting.enabled else None
        self._auth = build_auth_gate(settings)
        self._face_auth = FaceAuthVerifier.from_settings(settings.auth)
        self._security_alert = SecurityAlertDispatcher(settings.auth.alert_command)
        self._button = self._create_ptt_button(settings)
        self._bluetooth_button = self._create_ptt_button(settings)
        self._status = StatusController(self._dashboard_state, self._auth.is_authenticated)

    def _create_ptt_button(self, settings: Settings) -> ButtonPtt:
        """押す・離す・2回押し・取り消しを ARGOS の操作につないだ PTT ボタンを作る。"""
        return ButtonPtt(
            PttHandlers(
                on_press=self._on_ptt_press,
                on_release=self._on_ptt_release,
                on_double_click=self._on_double_click,
                on_cancel=self._on_cancel,
            ),
            should_record_short_press=self._is_auth_locked,
            timing=settings.ptt.double_click,
        )

    def _init_speech(self, settings: Settings) -> None:
        """音声合成と読み上げの制御、スロット切り替えの案内、相槌を作る。"""
        synthesizer = SpeechSynthesizer(
            settings,
            TtsEngines(self._tts_filter, self._voicevox, self._kokoro, self._tts_cache),
            SlotVoices(
                voicevox_speakers_by_slot_key(settings),
                settings.voicevox.speaker,
                lambda: app_slot_key(self._agent.current_name, self._agent.current_provider),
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
        is_muted = bool(self._saved_audio_state.muted)
        self._speech.set_muted(is_muted)
        self._dashboard_state.set_audio_muted(is_muted)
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

    def _init_notices(self, settings: Settings) -> None:
        """通知の読み上げ・Android 通知の見張り・本人確認の流れを作る。"""
        # 自分から鳴らす音（通知・後から届いた応答）は、最後に音声で操作された端末の1か所で鳴らす。
        self._speech_route = SpeechRoute()
        self._terminal_notices = TerminalNoticeHub()
        # 通知を声でも知らせる。運転中など、画面を見られないときに、気づけるようにする。
        self._notice_speaker = self._create_notice_speaker(settings)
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

    def _create_notice_speaker(self, settings: Settings) -> NoticeSpeaker:
        """通知を、読み上げてよいときだけ声で知らせる読み上げ役を作る。"""
        return NoticeSpeaker(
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

    def _init_runtime_state(self, settings: Settings) -> None:
        """動いている間に変わる状態（スレッド・ウェイクワードの印・入力機器）を初期値にする。"""
        self._microphone_enabled = True
        self._flags = UtteranceFlags()
        self._pending_speech_thread: threading.Thread | None = None
        self._monitors: list[PeriodicMonitor] = []
        self._worker: threading.Thread | None = None
        self._gpio: GpioPttInput | None = None
        self._bluetooth_media: BluetoothMediaInput | None = None
        self._input_profiles = input_profiles_with_legacy_knob(settings)
        self._profile_inputs = ProfileInputs(
            InputActions(
                press=self._on_ptt_press,
                release=self._on_ptt_release,
                cancel=self._on_cancel,
                next_slot=self._on_double_click,
                previous_slot=self._on_previous_slot,
                change_volume=self._on_knob_volume,
                is_recording=self._is_ptt_recording,
                is_auth_locked=self._is_auth_locked,
            ),
            settings.ptt.double_click,
        )
        # ノブで回した音量は、回し終わってからまとめて保存し、書き込み回数を減らす。
        self._volume_saver = VolumeSaveDebouncer(self._save_audio_state)
        self._wakeword = self._create_wakeword_flow(settings)

    def _create_wakeword_flow(self, settings: Settings) -> WakewordFlow:
        """ウェイクワードの検知から会話へ渡すまでの流れを作る。"""
        parts = WakewordParts(
            dashboard=self._dashboard_state,
            status=self._status,
            speech=self._speech,
            audio=self._audio,
            recorder=self._recorder,
            speech_route=self._speech_route,
            auth=self._auth_coord,
            judge=self._addressing_judge,
        )
        hooks = WakewordHooks(
            is_microphone_enabled=self._is_microphone_enabled,
            is_auth_locked=self._is_auth_locked,
            cancel_active_audio=self._cancel_active_audio,
            open_utterance_stream=self._open_utterance_stream,
            take_utterance_stream=self._take_utterance_stream,
            on_recording_audio=self._on_wakeword_recording_audio if self._stt_stream is not None else None,
            transcribe=self._transcribe_recording,
            handle_transcript=self._handle_transcript,
            greet=self._greet_on_interaction,
            report_error=self._report_error,
            remove_recording_file=self._remove_recording_file,
            save_stream_debug=self._save_stream_debug_recording,
            set_ready_or_locked=self._set_ready_or_locked,
            start_worker=self._start_worker,
        )
        return WakewordFlow(settings, parts, hooks, self._flags, self._shutdown)

    def _start_worker(self, target: Callable[[], None]) -> None:
        """発話の処理を、別のスレッドで始める。"""
        self._worker = threading.Thread(target=target, daemon=True)
        self._worker.start()

    def _init_terminal(self, settings: Settings) -> None:
        """端末 API のスロット操作・ターンの処理・窓口と、ダッシュボードのサーバーを作る。"""
        self._terminal_slots = TerminalSlots(
            SlotSwitchParts(
                settings, self._agent, self._status, self._slot_announcer, self._audio, self._speech, self._dashboard_state
            ),
            SlotSwitchHooks(
                sync_agent_display=self._sync_agent_display,
                set_ready_or_locked=self._set_ready_or_locked,
                start_pending_response=self._start_pending_slot_response,
                take_pending_response=self._take_pending_slot_response,
            ),
        )
        self._terminal_turns = self._create_terminal_turns(settings)
        self._terminal_gateway = TerminalGateway(
            GatewayParts(
                settings=settings,
                agent=self._agent,
                auth=self._auth_coord,
                dashboard=self._dashboard_state,
                speech=self._speech,
                status=self._status,
                speech_route=self._speech_route,
                notices=self._terminal_notices,
                turn_ids=self._terminal_turn_ids,
                progress_audio=self._progress_audio,
                backchannel=self._backchannel,
                stt_stream=self._stt_stream,
            ),
            GatewayServices(self._terminal_slots, self._terminal_turns, self._save_conversation_history),
        )
        self._dashboard_server = self._create_dashboard_server(settings)

    def _create_terminal_turns(self, settings: Settings) -> TerminalTurnRunner:
        """端末からの1ターンを進める役を作る。"""
        parts = TerminalTurnParts(
            settings=settings,
            agent=self._agent,
            status=self._status,
            dashboard=self._dashboard_state,
            speech=self._speech,
            auth=self._auth_coord,
            acknowledgement=self._acknowledgement,
            pending=self._pending_slot_speech,
            progress_audio=self._progress_audio,
        )
        hooks = TerminalTurnHooks(
            transcribe_wav=self._transcribe_wav,
            report_error=self._report_error,
            save_history=self._save_conversation_history,
            remove_file=self._remove_recording_file,
            is_current_slot_key=self._is_current_slot_key,
        )
        return TerminalTurnRunner(parts, hooks)

    def _create_dashboard_server(self, settings: Settings) -> DashboardServer | None:
        """設定に応じてHDMIダッシュボードサーバーを作成する。"""
        if not settings.dashboard.enabled:
            return None
        handlers = DashboardHandlers(
            control=self._handle_dashboard_control,
            event=self._handle_dashboard_event,
            terminal=self._terminal_gateway,
        )
        return DashboardServer(self._dashboard_state, build_dashboard_server_config(settings), handlers)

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
            self._profile_inputs.start(self._input_profiles, self._shutdown)
        self._wakeword.start(self._audio_input_stream)
        self._prewarm_backchannel()
        self._auth_coord.announce_required()
        self._auth_coord.start_status_monitor()
        self._start_monitors()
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

    def _start_monitors(self) -> None:
        """Runner の未配信の回収と、利用枠・Wi-Fi・Bluetooth の見張りを起動する。"""
        if isinstance(self._agent, RunnerJobSource):
            delivery = RunnerDeliveryMonitor(
                self._agent, self._runner_delivery, self._can_start_pending_response, self._start_pending_slot_response
            )
            self._monitors.append(delivery.start(self._shutdown))
        usage = self._agent_usage_monitor.start(self._settings.agent_usage.refresh_seconds, self._shutdown)
        if usage is not None:
            self._monitors.append(usage)
        # Wi-Fi と Bluetooth の状態はダッシュボードにだけ出すので、画面が無ければ取らない。
        if self._dashboard_server is not None:
            self._monitors.extend(self._device_status.start(self._settings.wifi_status_refresh_seconds, self._shutdown))

    def _can_start_pending_response(self) -> bool:
        """読み上げ中でも、預かった応答の読み上げ中でもなければTrueを返す。"""
        is_pending_running = self._pending_speech_thread is not None and self._pending_speech_thread.is_alive()
        return not self._is_speech_busy() and not is_pending_running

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
            slot_model(self._settings, self._agent.current_name, self._agent.current_provider),
            usage_provider(self._settings, self._agent.current_name, self._agent.current_provider),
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
        self._agent_usage_monitor.publish_pending()
        self._agent_usage_monitor.refresh()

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
        self._profile_inputs.recording_owner = None
        if not self._is_microphone_enabled():
            # マイクOFFでも録音・認証はしないが、スクリーンセーバーだけは解除する。
            log.info("マイクOFFのためPTT押下を無視します（画面のみ起こす）")
            self._dashboard_state.wake_display()
            return
        log.info("PTT ON: 録音開始")
        self._wakeword.disarm_followup()
        if self._flags.wakeword_recording.is_set():
            log.info("ウェイクワード録音中のPTT押下を発話継続として扱います")
            self._flags.ptt_hold.set()
            self._flags.confirmed_by_ptt.set()
            self._flags.awaiting_verification.clear()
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
        if self._flags.ptt_hold.is_set():
            log.info("ウェイクワード録音のPTT継続を解除します")
            self._flags.ptt_hold.clear()
            return
        generation = self._status.current_generation()
        if self._is_auth_locked():
            self._status.set(generation, "authenticating")
        else:
            self._status.set(generation, "transcribing")
        self._start_worker(self._process_recording)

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

    def _on_previous_slot(self) -> None:
        """PTT巡回対象のうち前の会話スロットへ切り替える。"""
        self._speech_route.use_mothership()
        previous = previous_cycle_slot(self._settings, self._agent.current_name, self._agent.current_provider)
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
        return bool(self._recorder.is_recording or self._flags.ptt_hold.is_set())

    def _on_knob_volume(self, delta: int) -> None:
        """ノブの回転でARGOSの読み上げ音量を上げ下げする。"""
        volume = self._audio.set_volume(self._audio.volume + delta)
        self._dashboard_state.set_audio_volume(volume)
        self._volume_saver.schedule()

    def _on_cancel(self) -> None:
        """処理中の音声入出力をキャンセルする。"""
        self._profile_inputs.recording_owner = None
        log.info("キャンセル要求: 録音破棄と再生停止")
        self._recorder.cancel()
        self._discard_utterance_stream()
        self._cancel_active_audio()
        self._set_ready_or_locked()

    def _cancel_active_audio(self) -> int:
        """再生中と未再生の読み上げチャンクを無効化し、新しい世代を返す。"""
        self._slot_announcer.cancel()
        generation = self._status.invalidate()
        self._audio.cancel()
        return generation

    def _current_cancel_generation(self) -> int:
        """現在の世代トークンを返す。"""
        return self._status.current_generation()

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
            volume = self._audio.set_volume(_volume_from(payload, self._audio.volume))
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
            self._profile_inputs.mark_idle()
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
        if first_reply is None or stream is None:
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
        if self._flags.awaiting_verification.is_set():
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
        slot_key = app_slot_key(slot_name, slot_provider)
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
            prompt = prompt_after_first_reply(text)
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
                self._pending_slot_speech.put(slot_key, response)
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
        return format_local_turns(turns, datetime.datetime.now()) + prompt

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
        progress = self._settings.agent_progress
        announcer = AgentProgressAnnouncer(
            speak_if_current,
            ProgressTiming(progress.first_delay_seconds, progress.interval_seconds),
            ProgressPhrases(progress.start_phrases, progress.wait_phrases),
            ProgressOpening(user_text, self._acknowledgement, first_reply),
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
            self._flags.wakeword_recording.clear()
            self._flags.ptt_hold.clear()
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
        return slot_key == app_slot_key(self._agent.current_name, self._agent.current_provider)

    def _take_pending_slot_response(self) -> str:
        """現在スロットの未読応答を取り出し、未読表示を解除する。なければ空文字を返す。"""
        slot_key = app_slot_key(self._agent.current_name, self._agent.current_provider)
        response = self._pending_slot_speech.take(slot_key)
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
        slot_key = app_slot_key(self._agent.current_name, self._agent.current_provider)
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
        slot_key = app_slot_key(self._agent.current_name, self._agent.current_provider)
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
        timer = threading.Timer(RESTART_DELAY_SECONDS, self._stop_components)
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
        # 保存待ちの音量を、終了前に書き込んでおく。
        self._volume_saver.flush()
        self._wakeword.stop()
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


def _volume_from(payload: Mapping[str, object], current: int) -> int:
    """ダッシュボードの操作から音量を読む。無ければ今の音量、数として読めなければ ValueError。"""
    raw = payload.get("volume", current)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError(f"音量は数値で指定してください: {raw!r}")
    return int(raw)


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
