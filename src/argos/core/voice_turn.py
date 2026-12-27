"""母艦での会話の1ターン。録音の文字起こしから、振り分け・エージェントの応答の読み上げまでを進める。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from argos.config.agent_slot import runtime_slot_key
from argos.config.settings import Settings
from argos.core.agent_progress import (
    AgentProgressAnnouncer,
    ProgressOpening,
    ProgressPhrases,
    ProgressTiming,
)
from argos.core.agent_prompt import prompt_after_first_reply
from argos.core.app_components import UtteranceRecorder
from argos.core.auth_coordinator import AuthCoordinator
from argos.core.fast_route import FastRoute, LocalTurns
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.speech_controller import SpeechController
from argos.core.status_controller import StatusController
from argos.core.transcription import Transcriber
from argos.core.utterance_stream import UtteranceStreamHolder
from argos.hardware.recording import check_audio_level
from argos.services.acknowledgement.selector import AcknowledgementSelector
from argos.services.agent.client import AgentClient
from argos.services.agent.runner.client import RunnerSlotBusyError
from argos.services.dashboard.state import DashboardState
from argos.services.stt.stream import SttStreamUtterance

log = logging.getLogger(__name__)

# ログに残す応答の長さ（文字数）。
RESPONSE_LOG_MAX_CHARS = 300
# エージェントのエラーのうち、利用枠の上限に当たったと分かる言葉。
LIMIT_ERROR_WORDS = ("rate limit", "quota", "limit")
# stt-gateway が作った最初の返事を待って取り出す関数。
FirstReply = Callable[[], str | None]


@dataclass(frozen=True)
class VoiceTurnParts:
    """会話の1ターンで使う部品。"""

    settings: Settings
    agent: AgentClient
    status: StatusController
    dashboard: DashboardState
    speech: SpeechController
    acknowledgement: AcknowledgementSelector
    pending: PendingSlotSpeech
    auth: AuthCoordinator
    recorder: UtteranceRecorder
    utterance_streams: UtteranceStreamHolder
    transcriber: Transcriber
    fast_route: FastRoute
    local_turns: LocalTurns


@dataclass(frozen=True)
class VoiceTurnHooks:
    """会話の1ターンから呼ぶ、ARGOS 側の操作。"""

    report_error: Callable[[str, Exception], None]
    greet: Callable[[], None]
    save_history: Callable[[], None]
    is_current_slot_key: Callable[[str], bool]
    remove_recording_file: Callable[[str], None]
    save_stream_debug: Callable[[str, SttStreamUtterance | None, str], None]
    mark_inputs_idle: Callable[[], None]


class VoiceTurn:
    """PTT の録音や文字の入力を、エージェントの応答の読み上げまで進める。"""

    def __init__(self, parts: VoiceTurnParts, hooks: VoiceTurnHooks) -> None:
        """部品と、ARGOS 側の操作を受け取る。"""
        self._parts = parts
        self._hooks = hooks

    def process_recording(self) -> None:
        """録音済み WAV を STT、LLMエージェント、TTS の順に処理する。"""
        parts = self._parts
        token = parts.status.current_generation()
        wav_path = ""
        stream: SttStreamUtterance | None = None
        try:
            wav_path = parts.recorder.stop()
            stream = parts.utterance_streams.take()
            transcript = self._transcribe(wav_path, stream, token)
            if transcript and parts.auth.ensure_authenticated(transcript, token):
                self._hooks.greet()
                self.handle_transcript(transcript, stream)
        except Exception as exc:
            log.exception("音声処理に失敗しました")
            self._hooks.report_error("録音", exc)
            parts.speech.speak_status(f"処理に失敗しました。{exc}")
        finally:
            self._finish_recording(wav_path, stream)
            parts.status.finish(token)

    def _transcribe(self, wav_path: str, stream: SttStreamUtterance | None, token: int) -> str:
        """録音を文字起こしする。失敗・空なら空文字を返す（ロック中の空の発話は顔認証を試す）。"""
        level = check_audio_level(wav_path)
        log.info("PTT録音音量: RMS=%.1f", level)
        try:
            transcript = self._parts.transcriber.transcribe_recording(wav_path, stream)
        except Exception as exc:
            log.exception("文字起こしに失敗しました")
            self._hooks.report_error("文字起こし", exc)
            return ""
        if transcript:
            return transcript
        log.info("文字起こし結果が空でした: wav=%s RMS=%.1f", wav_path, level)
        if self._parts.auth.is_locked():
            # ロック中なら無言でも顔認証で解除を試す（PTT短押し想定）。
            self._parts.auth.ensure_authenticated("", token)
        else:
            self._parts.dashboard.add_error_notification("文字起こし", "音声を認識できませんでした。")
        return ""

    def _finish_recording(self, wav_path: str, stream: SttStreamUtterance | None) -> None:
        """発話のストリームと録音ファイルを片付け、入力機器を待機に戻す。"""
        if stream is not None:
            stream.close()
            self._hooks.save_stream_debug(wav_path, stream, "ptt")
        else:
            # 録音の停止に失敗したときも、送りかけの発話を残さない。
            self._parts.utterance_streams.discard()
        if wav_path:
            self._hooks.remove_recording_file(wav_path)
        self._hooks.mark_inputs_idle()

    def handle_transcript(self, transcript: str, stream: SttStreamUtterance | None) -> None:
        """文字起こし結果をエージェントへ渡す。ストリーミングの発話なら、最初の返事も使う。"""
        first_reply = self._first_reply_from(stream)
        if first_reply is None or stream is None:
            self.handle_text(transcript)
        else:
            # 高速振り分けでツールが片付けたときは最初の返事を使わないので、接続を閉じられるようにする。
            self.handle_text(transcript, first_reply=first_reply, discard_first_reply=stream.close)

    def _first_reply_from(self, stream: SttStreamUtterance | None) -> FirstReply | None:
        """ストリーミングで送った発話から、最初の返事を待って取り出す関数を返す。"""
        if stream is None or stream.failed:
            return None
        timeout = self._parts.settings.stt.gateway_ack_timeout_seconds
        return lambda: stream.wait_ack(timeout)

    def handle_text(
        self,
        text: str,
        *,
        first_reply: FirstReply | None = None,
        discard_first_reply: Callable[[], None] | None = None,
    ) -> None:
        """テキストをLLMエージェントに送り、応答を読み上げる。

        first_reply は、待機中の開始メッセージに使う最初の返事を返す関数（stt-gateway の ack）。
        高速振り分けが有効なら、先にツールで片付くか確かめる（片付いたらエージェントは呼ばない）。
        """
        parts = self._parts
        log.info("ユーザ発話: %s", text)
        name, provider = parts.agent.current_name, parts.agent.current_provider
        generation = parts.status.current_generation()
        parts.dashboard.add_message("user", text)
        if parts.fast_route.route(text, generation, discard_first_reply):
            return
        parts.dashboard.set_slot_busy(name, provider, True)
        parts.status.set(generation, "thinking")
        announcer = self.start_agent_progress(text, runtime_slot_key(name, provider), first_reply)
        message_id = parts.dashboard.add_message("assistant", "", streaming=True)
        try:
            self._speak_agent_response(self._prompt_for(text, announcer), (name, provider), announcer, message_id)
        except RunnerSlotBusyError as exc:
            log.info("エージェントスロットが処理中です: %s", exc)
            parts.speech.speak_status("前の応答がまだ処理中だよ。少し待ってね。")
        except Exception as exc:
            log.exception("エージェント応答の取得に失敗しました")
            self._hooks.report_error("エージェント", exc)
            parts.speech.speak_status(_agent_failure_phrase(exc))
        finally:
            parts.dashboard.set_slot_busy(name, provider, False)
            parts.dashboard.finish_message(message_id)
            self._hooks.save_history()
            if announcer is not None:
                announcer.stop()
            parts.status.finish(generation)

    def _prompt_for(self, text: str, announcer: AgentProgressAnnouncer | None) -> str:
        """エージェントへ渡す依頼を作る。ダッシュボードと会話の記録には、補足のない元の発話を残す。"""
        # 最初の返事を読み上げたときだけ、本回答が受け止めを繰り返さないよう補足を付ける。
        prompt = prompt_after_first_reply(text) if announcer is not None and announcer.used_first_reply else text
        return self._parts.local_turns.prefix(prompt)

    def _speak_agent_response(
        self, prompt: str, slot: tuple[str, str], announcer: AgentProgressAnnouncer | None, message_id: str
    ) -> None:
        """エージェントの応答を読み上げる。途中でスロットを切り替えていたら、未読応答として残す。"""
        parts = self._parts
        name, provider = slot
        slot_key = runtime_slot_key(name, provider)
        response = parts.speech.speak_response_stream(
            stop_progress_on_first_delta(parts.agent.ask_stream(prompt), announcer),
            dashboard_message_id=message_id,
            slot_key=slot_key,
        )
        log.info("エージェント応答: %s", response[:RESPONSE_LOG_MAX_CHARS])
        if response and not self._hooks.is_current_slot_key(slot_key):
            parts.pending.put(slot_key, response)
            parts.dashboard.set_slot_unread(name, provider, True)
            parts.dashboard.add_notification(f"{name} 応答完了", "スロットを切り替えると読み上げます。", source="ARGOS")

    def start_agent_progress(
        self, user_text: str = "", slot_key: str = "", first_reply: FirstReply | None = None
    ) -> AgentProgressAnnouncer | None:
        """設定に応じてエージェント待機中の進捗音声を開始する。"""
        progress = self._parts.settings.agent_progress
        if not progress.voice:
            return None

        def speak_if_current(text: str) -> None:
            """現在スロットの待機通知だけ読み上げる。"""
            if not slot_key or self._hooks.is_current_slot_key(slot_key):
                self._parts.speech.speak_status(text)

        announcer = AgentProgressAnnouncer(
            speak_if_current,
            ProgressTiming(progress.first_delay_seconds, progress.interval_seconds),
            ProgressPhrases(progress.start_phrases, progress.wait_phrases),
            ProgressOpening(user_text, self._parts.acknowledgement, first_reply),
        )
        announcer.start()
        return announcer


def stop_progress_on_first_delta(deltas: Iterable[str], announcer: AgentProgressAnnouncer | None) -> Iterator[str]:
    """エージェント本文が届いた時点で進捗音声を止める。"""
    is_stopped = announcer is None
    for delta in deltas:
        if not is_stopped and announcer is not None:
            announcer.stop()
            is_stopped = True
        yield delta


def _agent_failure_phrase(exc: Exception) -> str:
    """エージェントの失敗を知らせる言い回しを返す。利用枠の上限なら、その旨を伝える。"""
    message = str(exc).lower()
    if any(word in message for word in LIMIT_ERROR_WORDS):
        return "リミット制限に達しました。"
    return "エージェントの応答取得に失敗しました。"
