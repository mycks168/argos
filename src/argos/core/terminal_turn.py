"""端末からの1ターン（音声か文字の入力から、エージェントの応答を返すまで）を進める。"""

from __future__ import annotations

import base64
import logging
import tempfile
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass, field
from typing import cast

from argos.config.settings import Settings
from argos.core.agent_progress import select_progress_start_phrase
from argos.core.auth_coordinator import AuthCoordinator
from argos.core.fast_route import FastRoute, LocalTurns, ToolAnswer
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.speech_controller import SpeechController
from argos.core.status_controller import StatusController
from argos.core.terminal_agent_stream import (
    ProgressAudioStore,
    RunnerDeliveryAcknowledger,
    TerminalAgentStreamState,
    ask_for_terminal,
    progress_event,
    queued_deltas,
    start_agent_stream,
    until,
    wait_for_first_delta,
)
from argos.core.terminal_stream_turn import TurnEvent
from argos.core.terminal_turn_request import TurnRequest, TurnTarget
from argos.services.acknowledgement.selector import AcknowledgementSelector
from argos.services.agent.client import AgentClient
from argos.services.agent.console.protocol import split_terminal_input
from argos.services.agent.runner.client import RunnerSlotBusyError
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

# ログに残す応答の長さ（文字数）。
RESPONSE_LOG_MAX_CHARS = 300
BUSY_EVENT: TurnEvent = {"event": "error", "message": "前の応答がまだ処理中です", "code": "busy"}


@dataclass(frozen=True)
class TerminalTurnParts:
    """端末のターンで使う部品。"""

    settings: Settings
    agent: AgentClient
    status: StatusController
    dashboard: DashboardState
    speech: SpeechController
    auth: AuthCoordinator
    acknowledgement: AcknowledgementSelector
    pending: PendingSlotSpeech
    progress_audio: ProgressAudioStore
    fast_route: FastRoute
    local_turns: LocalTurns


@dataclass(frozen=True)
class TerminalTurnHooks:
    """端末のターンから呼ぶ、ARGOS 側の操作。"""

    transcribe_wav: Callable[[str], str]
    report_error: Callable[[str, Exception], None]
    save_history: Callable[[], None]
    remove_file: Callable[[str], None]
    is_current_slot_key: Callable[[str], bool]
    accept_call_text: Callable[[str], str | None]
    # 声の依頼で切り替えたあとの、案内と未読応答のイベント（引数は案内の文と、声を付けるか。戻り値は未読応答の本文）
    spoken_switch_events: Callable[[str, bool], Generator[TurnEvent, None, str]]


@dataclass
class ResponseProgress:
    """応答を返している途中の状態。"""

    message_id: str
    # ターンを始めたときの世代。途中で取り消されたら、表示の更新は無視される。
    token: int
    full_response: str = ""
    audio_seq: int = 0
    # 端末で鳴らせなかった部分があるか。あれば、返事を未読応答に回す。
    is_cut: bool = False
    stream_state: TerminalAgentStreamState | None = field(default=None)


class TerminalTurnRunner:
    """端末のターンを、入力・本人確認・エージェントの応答の段階で進める。"""

    def __init__(self, parts: TerminalTurnParts, hooks: TerminalTurnHooks) -> None:
        """部品と、ARGOS 側の操作を受け取る。"""
        self._parts = parts
        self._hooks = hooks

    def run(self, request: TurnRequest) -> Iterator[TurnEvent]:
        """端末ターンを処理し、SSE用イベントを順に生成する。発話・応答はダッシュボードにも記録する。"""
        text, agent_stream = split_terminal_input(request.text)
        target = self._resolve_target(request)
        if isinstance(target, str):
            yield {"event": "error", "message": target}
            return
        if request.is_relayed:
            yield from self._run_relayed(text or "", target, request)
            return
        # 端末ターンの進行を母艦ダッシュボードの状態枠へも反映する。
        token = self._parts.status.current_generation()
        # 端末PTTでもキオスク画面のスクリーンセーバーを解除する。
        self._parts.dashboard.wake_display()
        try:
            transcript = yield from self._read_input(text, request.wav_bytes, token)
            if transcript is not None:
                transcript = yield from self._accepted_input(transcript, request.is_wakeword_call)
            if transcript is None or not (yield from self._passes_auth(transcript, token)):
                return
            yield from self._respond(transcript, target, request, agent_stream, token)
        finally:
            # 全経路で母艦の状態枠を休止（待機中）へ戻す。stale世代なら無視される。
            self._parts.status.finish(token)

    def _run_relayed(self, text: str, target: TurnTarget, request: TurnRequest) -> Iterator[TurnEvent]:
        """チャットなどから届いた相談に答える。ロック中は、合言葉として照合せずに断る。"""
        if not text.strip():
            yield {"event": "error", "message": "テキストが空です"}
        elif self._parts.auth.is_locked():
            yield {"event": "error", "message": "本人確認が必要です", "code": "locked"}
        elif self._parts.dashboard.is_slot_busy(target.name, target.provider):
            # 渡してから断られると、答えのない発言が会話の履歴に残るので、先に確かめる。
            yield BUSY_EVENT
        else:
            yield from self._respond(text.strip(), target, request, None, self._parts.status.current_generation())

    def _resolve_target(self, request: TurnRequest) -> TurnTarget | str:
        """答えるスロットを決める。決められなければ、端末へ返すエラー文を返す。"""
        is_explicit = bool(request.slot_name or request.slot_provider)
        if is_explicit and not (request.slot_name and request.slot_provider):
            return "スロット名とproviderが必要です"
        agent = self._parts.agent
        name = request.slot_name if is_explicit else agent.current_name
        provider = request.slot_provider if is_explicit else agent.current_provider
        if not any(slot.name == name and slot.provider == provider for slot in self._parts.settings.agent.slots):
            return "エージェントスロットが見つかりません"
        return TurnTarget(name, provider, is_explicit)

    def _read_input(
        self, text: str | None, wav_bytes: bytes | None, token: int
    ) -> Generator[TurnEvent, None, str | None]:
        """テキストならそのまま、音声ならSTTで文字起こしして返す。使えなければエラーを返して None。"""
        transcript: str | None
        if text is not None:
            transcript = text.strip()
            if not transcript:
                log.info("端末テキストターンの入力が空でした")
                yield {"event": "error", "message": "テキストが空です"}
                return None
        else:
            transcript = yield from self._transcribe(wav_bytes or b"", token)
        return transcript

    def _accepted_input(self, transcript: str, is_wakeword_call: bool) -> Generator[TurnEvent, None, str | None]:
        """会話へ渡す入力を端末へ返す。呼びかけの発話が確かめを通らなければ、何も言わずに終えて None。"""
        if is_wakeword_call:
            accepted = self._hooks.accept_call_text(transcript)
            if accepted is None:
                # 呼びかけでない声に答えないだけなので、エラー音を鳴らさずに終えさせる。
                yield {"event": "done", "text": ""}
                return None
            transcript = accepted
        yield {"event": "transcript", "text": transcript}
        log.info("端末ユーザ入力: %s", transcript)
        return transcript

    def _transcribe(self, wav_bytes: bytes, token: int) -> Generator[TurnEvent, None, str | None]:
        """録音を一時ファイルに書いて文字起こしする。失敗・空ならエラーを返して None。"""
        with tempfile.NamedTemporaryFile(prefix="argos-terminal-", suffix=".wav", delete=False) as recording:
            recording.write(wav_bytes)
            wav_path = recording.name
        try:
            self._parts.status.set(token, "transcribing")
            try:
                transcript = self._hooks.transcribe_wav(wav_path)
            except Exception as exc:
                log.exception("端末ターンの文字起こしに失敗しました")
                self._hooks.report_error("文字起こし", exc)
                yield {"event": "error", "message": "文字起こしに失敗しました"}
                return None
        finally:
            self._hooks.remove_file(wav_path)
        if not transcript:
            log.info("端末ターンの文字起こし結果が空でした")
            self._parts.dashboard.add_error_notification("文字起こし", "音声を認識できませんでした。")
            yield {"event": "error", "message": "音声を認識できませんでした"}
            return None
        return transcript

    def _passes_auth(self, transcript: str, token: int) -> Generator[TurnEvent, None, bool]:
        """ローカル録音と同じ本人確認ゲートを通す。通らなければ、端末への返事を返して False。

        ロック中は入力を本人確認扱いにし、合言葉一致で母艦と共有の認証状態を解除する（顔認証は母艦カメラ依存）。
        """
        auth = self._parts.auth
        if auth.ensure_authenticated(transcript, token):
            return True
        if auth.is_locked():
            yield {"event": "error", "message": "本人確認が必要です。合言葉を入力してね。"}
        else:
            # キーワードで解除できたが、この入力自体は本人確認用なのでエージェントへは渡さない。
            yield {"event": "text", "delta": "本人確認しました。"}
            yield {"event": "done", "text": "本人確認しました。"}
        return False

    def _respond(
        self,
        transcript: str,
        target: TurnTarget,
        request: TurnRequest,
        agent_stream: Iterable[str] | None,
        token: int,
    ) -> Iterator[TurnEvent]:
        """発話を履歴へ足し、エージェントの応答を返す。失敗したらエラーを返す。"""
        dashboard = self._parts.dashboard
        if not request.is_relayed:
            self._parts.status.set(token, "thinking")
        dashboard.add_message_to_slot(target.name, target.provider, "user", transcript)
        dashboard.set_slot_busy(target.name, target.provider, True)
        progress = ResponseProgress(
            message_id=dashboard.add_message_to_slot(target.name, target.provider, "assistant", "", streaming=True),
            token=token,
        )
        try:
            yield from self._stream_response(transcript, target, request, agent_stream, progress)
        except RunnerSlotBusyError as exc:
            log.info("端末ターンでエージェントスロットが処理中です: %s", exc)
            yield BUSY_EVENT
        except Exception as exc:
            log.exception("端末ターンのエージェント応答取得に失敗しました")
            self._hooks.report_error("エージェント", exc)
            yield {"event": "error", "message": "エージェント応答の取得に失敗しました"}
        finally:
            dashboard.set_slot_busy(target.name, target.provider, False)
            dashboard.finish_message(progress.message_id)
            self._hooks.save_history()

    def _stream_response(
        self,
        transcript: str,
        target: TurnTarget,
        request: TurnRequest,
        agent_stream: Iterable[str] | None,
        progress: ResponseProgress,
    ) -> Iterator[TurnEvent]:
        """ツールかエージェントの応答を、音声付きか文だけで返し、最後に完了のイベントを返す。"""
        answer = self._tool_answer(transcript, request, progress.token) if agent_stream is None else None
        if answer is not None and answer.has_switched_slot:
            yield from self._switched_slot_events(answer.reply, request, progress)
            return
        if answer is not None:
            agent_stream = [answer.reply]
        if agent_stream is None:
            deltas, progress.stream_state = yield from self._deltas_with_progress(transcript, target, request)
        else:
            deltas = iter(agent_stream)
        has_left_slot = self._slot_left_check(target)
        if request.want_audio:
            yield from self._stream_with_audio(deltas, target, has_left_slot, progress)
        # テキスト出力のみの会話と、スロットを切り替えた後の残りは、TTS合成を通さず応答差分だけを返す。
        for delta in deltas:
            if not delta:
                continue
            progress.is_cut = progress.is_cut or request.want_audio
            yield self._append_text(progress, delta)
        if not request.is_relayed:
            # 届いた相談と答えは本人どうしの話なので、ログに残さない。
            log.info("端末エージェント応答: %s", progress.full_response[:RESPONSE_LOG_MAX_CHARS])
        yield self._finish_response(target, progress)
        self._acknowledge_stream(progress.stream_state)

    def _tool_answer(self, transcript: str, request: TurnRequest, token: int) -> ToolAnswer | None:
        """高速振り分けでツールが片付けたら、その返事を返す。エージェントへ渡すなら None。"""
        return self._parts.fast_route.answer(transcript, token) if request.can_use_tools else None

    def _switched_slot_events(self, reply: str, request: TurnRequest, progress: ResponseProgress) -> Iterator[TurnEvent]:
        """スロットを切り替えた返事と、切り替え先の未読応答を返す。

        ふつうの応答と同じに扱うと、離れたスロットの返事として未読に回るので、分けて返す。
        """
        self._parts.dashboard.append_message(progress.message_id, reply)
        unread = yield from self._hooks.spoken_switch_events(reply, request.want_audio)
        yield {"event": "done", "text": f"{reply}\n{unread}" if unread else reply}

    def _agent_prompt(self, transcript: str, request: TurnRequest) -> str:
        """エージェントへ渡す依頼を作る。ARGOS への話しかけなら、ARGOS だけで済ませた会話を前に足す。"""
        return self._parts.local_turns.prefix(transcript) if request.can_use_tools else transcript

    def _stream_with_audio(
        self,
        deltas: Iterator[str],
        target: TurnTarget,
        has_left_slot: Callable[[], bool],
        progress: ResponseProgress,
    ) -> Iterator[TurnEvent]:
        """応答テキストの差分と、文単位で合成したWAVを交互に返す。

        利用者が別のスロットへ切り替えたら、合成をやめ、残りは呼び出し元で文だけ返す。
        """
        stream = self._parts.speech.synthesize_response_stream(until(deltas, has_left_slot), target.slot_key)
        for kind, payload in stream:
            if kind == "text":
                if not progress.full_response:
                    self._parts.status.set(progress.token, "speaking")
                yield self._append_text(progress, str(payload))
            elif has_left_slot():
                progress.is_cut = True
            else:
                encoded = base64.b64encode(payload).decode("ascii") if isinstance(payload, (bytes, bytearray)) else ""
                yield {"event": "audio", "seq": progress.audio_seq, "format": "wav", "data": encoded}
                progress.audio_seq += 1

    def _append_text(self, progress: ResponseProgress, delta: str) -> TurnEvent:
        """応答の差分を履歴へ足し、端末へ送るイベントにする。"""
        progress.full_response += delta
        self._parts.dashboard.append_message(progress.message_id, delta)
        return {"event": "text", "delta": delta}

    def _finish_response(self, target: TurnTarget, progress: ResponseProgress) -> TurnEvent:
        """応答の終わりに、未読の扱いを決めて完了のイベントを返す。"""
        response = progress.full_response
        is_deferred = bool(response) and progress.is_cut
        if is_deferred:
            # 切り替えた先から戻ったときに、ARGOS 本体と同じく、未読応答として読み上げる。
            self._parts.pending.put(target.slot_key, response)
        if response and not self._hooks.is_current_slot_key(target.slot_key):
            self._parts.dashboard.set_slot_unread(target.name, target.provider, True)
            self._parts.dashboard.notify_response(
                target.name, target.provider, "応答完了", "スロットを切り替えると回答を確認できます。"
            )
        done: TurnEvent = {"event": "done", "text": response}
        if is_deferred:
            # 端末は、鳴らさなかった返事の文を「ARGOS: …」として出さない。
            done["deferred"] = True
        return done

    def _deltas_with_progress(
        self, transcript: str, target: TurnTarget, request: TurnRequest
    ) -> Generator[TurnEvent, None, tuple[Iterator[str], TerminalAgentStreamState | None]]:
        """Web音声ターンだけ進捗音声を先行させ、後続の回答差分列を返す。

        first_reply があれば（端末のストリーミング）、stt-gateway が作った最初の返事を開始の声かけに使う。
        """
        settings = self._parts.settings
        name, provider = target.stream_slot
        prompt = self._agent_prompt(transcript, request)
        if not request.want_audio or not settings.agent_progress.voice:
            return iter(ask_for_terminal(self._parts.agent, prompt, (name, provider))), None
        start_phrase = (request.first_reply() if request.first_reply is not None else None) or (
            select_progress_start_phrase(transcript, self._parts.acknowledgement, settings.agent_progress.start_phrases)
        )
        start_event = self.progress_event(start_phrase, target.slot_key)
        if start_event is not None:
            yield start_event
        state = start_agent_stream(lambda record: ask_for_terminal(self._parts.agent, prompt, (name, provider), record))
        has_left_slot = self._slot_left_check(target)

        def progress_for(phrase: str) -> TurnEvent | None:
            """スロットを離れていなければ、待ちの言い回しの音声を作る。"""
            return None if has_left_slot() else self.progress_event(phrase, target.slot_key)

        first_delta = yield from wait_for_first_delta(state, settings.agent_progress, progress_for)
        return queued_deltas(state, first_delta), state

    def progress_event(self, text: str, slot_key: str) -> TurnEvent | None:
        """短い進捗音声を内容ハッシュURLで参照できるSSEイベントにする。合成できなければ None。"""
        wav_data = self._parts.speech.synthesize_status_audio(text, slot_key)
        if wav_data is None:
            return None
        return progress_event(text, self._parts.progress_audio.add(wav_data))

    def _slot_left_check(self, target: TurnTarget) -> Callable[[], bool]:
        """端末の会話の途中で、利用者が別のスロットへ切り替えたかを判定する関数を返す。

        スロットを指定した会話（グリッドの画面など）は、選択中のスロットと関係なく続けるため対象外にする。
        """
        if target.is_explicit:
            return lambda: False
        return lambda: not self._hooks.is_current_slot_key(target.slot_key)

    def _acknowledge_stream(self, state: TerminalAgentStreamState | None) -> None:
        """done送信後に再開されたRunnerジョブだけを配信済みにする。"""
        if state is None or not state.completed_job_id:
            return
        # 切断時はここへ到達せず、Runnerの未配信回収が完成回答を補完する。
        self._hooks.save_history()
        cast(RunnerDeliveryAcknowledger, self._parts.agent).mark_delivered(state.completed_job_id)
