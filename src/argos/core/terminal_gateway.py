"""端末 API（ダッシュボードの受け口）へ渡す、ARGOS 本体の窓口。"""

from __future__ import annotations

import logging
import queue
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from argos.config.agent_slot import runtime_slot_key
from argos.config.settings import Settings
from argos.core.auth_coordinator import AuthCoordinator
from argos.core.backchannel_player import BackchannelPlayer
from argos.core.call_acceptance import CallAcceptance
from argos.core.called_turn import CalledTurn
from argos.core.mothership_calls import MothershipCalls
from argos.core.speech_controller import SpeechController
from argos.core.speech_route import SpeechRoute, TerminalNoticeHub
from argos.core.status_controller import StatusController
from argos.core.terminal_agent_stream import ProgressAudioStore
from argos.core.terminal_slots import TerminalSlots, audio_event
from argos.core.terminal_stream_turn import (
    TerminalStreamPorts,
    TerminalStreamTurn,
    TurnEvent,
)
from argos.core.terminal_turn import TerminalTurnRunner
from argos.core.terminal_turn_request import FirstReply, TurnRequest
from argos.core.terminal_turn_ids import TerminalTurnIds
from argos.services.agent.background.text import background_text
from argos.services.agent.client import AgentClient
from argos.services.agent.console.protocol import (
    ConsoleCommand,
    ConsoleResponse,
    ObservedTerminalInput,
)
from argos.services.agent.console.registry import ConsoleRegistry
from argos.services.dashboard.state import DashboardState
from argos.services.stt.stream import SttStreamClient, SttStreamUtterance

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GatewayParts:
    """窓口が使う部品。"""

    settings: Settings
    agent: AgentClient
    auth: AuthCoordinator
    dashboard: DashboardState
    speech: SpeechController
    status: StatusController
    speech_route: SpeechRoute
    notices: TerminalNoticeHub
    turn_ids: TerminalTurnIds
    progress_audio: ProgressAudioStore
    backchannel: BackchannelPlayer
    stt_stream: SttStreamClient | None
    mothership_calls: MothershipCalls
    call_acceptance: CallAcceptance


@dataclass(frozen=True)
class GatewayServices:
    """窓口が仕事を任せる先。"""

    slots: TerminalSlots
    turns: TerminalTurnRunner
    save_history: Callable[[], None]


class TerminalGateway:
    """PiZero端末API（Terminal API）を DashboardServer へ渡す窓口。

    DashboardServer が ARGOS 本体の内部実装へ直接依存しないよう、端末向けの操作だけを公開する。
    """

    def __init__(self, parts: GatewayParts, services: GatewayServices) -> None:
        """部品と仕事を任せる先を受け取り、端末の中継の登録簿を作る。"""
        self._parts = parts
        self._services = services
        self._console = ConsoleRegistry(parts.settings)

    def list_slots(self) -> TurnEvent:
        """エージェントスロット一覧と現在スロットを返す。"""
        payload = self._services.slots.list_slots()
        slots = payload["slots"]
        if isinstance(slots, list):
            for slot in slots:
                slot["execution_mode"] = self._console.execution_mode(str(slot["name"]), str(slot["provider"]))
        return payload

    def console_request(self, command: ConsoleCommand) -> ConsoleResponse:
        """型付きの端末搬送操作を登録簿へ委譲する。"""
        if self._parts.auth.is_locked():
            raise RuntimeError("本人確認が必要です。ARGOSの音声入力で本人確認してください")
        return self._console.execute(command)

    def close_console(self) -> None:
        """サーバー終了時にattachクライアントだけを回収する。"""
        self._console.close()

    def next_slot(self, *, keeps_unread: bool = False) -> TurnEvent:
        """次のエージェントスロットへ巡回切替し、切替後の状態を返す。keeps_unread なら未読応答を鳴らさずに残す。"""
        return self._services.slots.next_slot(leaves_unread=keeps_unread)

    def previous_slot(self, *, keeps_unread: bool = False) -> TurnEvent:
        """前のエージェントスロットへ巡回切替し、切替後の状態を返す。keeps_unread なら未読応答を鳴らさずに残す。"""
        return self._services.slots.previous_slot(leaves_unread=keeps_unread)

    def use_terminal_speech(self) -> None:
        """通知を受け取れる端末で音声の操作があった。以後、ARGOSから鳴らす音を端末へ送る。"""
        self._parts.speech_route.use_terminal()

    def subscribe_notices(self, last_notice_id: int | None = None) -> queue.Queue[TurnEvent]:
        """端末の通知ストリームを1本つなぎ、知らせの受け口を返す。last_notice_id は端末が最後に受け取った番号。"""
        return self._parts.notices.subscribe(last_notice_id)

    def unsubscribe_notices(self, listener: queue.Queue[TurnEvent]) -> None:
        """端末の通知ストリームを外す。"""
        self._parts.notices.unsubscribe(listener)

    def switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[TurnEvent]:
        """次か前のスロットへ切り替え、案内と未読応答を端末向けのイベントで返す。"""
        return self._services.slots.switch_slot_events(is_next, want_audio)

    def select_slot(self, name: str, provider: str, *, keeps_unread: bool = False) -> TurnEvent:
        """指定されたエージェントスロットへ切り替え、切替後の状態を返す。未読応答はどこでも鳴らさない。

        keeps_unread なら、未読応答をあとで読めるように残す。
        """
        if keeps_unread:
            return self._services.slots.select_slot(name, provider, leaves_unread=True)
        return self._services.slots.select_slot_quietly(name, provider)

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[TurnEvent]:
        """指定スロットへ切り替え、未読応答を選んだ画面向けのイベントで返す。"""
        return self._services.slots.select_slot_events(name, provider, want_audio)

    def slot_history(self, name: str, provider: str) -> TurnEvent:
        """指定スロットの会話履歴を返す。"""
        return self._services.slots.slot_history(name, provider)

    def progress_audio(self, asset_id: str) -> bytes | None:
        """ブラウザがURL参照した進捗音声を返す。"""
        return self._parts.progress_audio.get(asset_id)

    def claim_turn_id(self, turn_id: str) -> bool:
        """送り直しの発話 ID を受け取り済みにする。受け取り済みならFalseを返す。"""
        return self._parts.turn_ids.claim(turn_id)

    def process_turn(
        self,
        wav_bytes: bytes | None = None,
        *,
        text: str | None = None,
        want_audio: bool = True,
        slot_name: str = "",
        slot_provider: str = "",
    ) -> Iterator[TurnEvent]:
        """録音WAVまたはテキストを処理し、SSE用イベントを順に生成する。

        スロットを指定した発話は、選んだエージェントに頼むものなので、高速振り分けで片付けない。
        """
        request = TurnRequest(wav_bytes, text, want_audio, slot_name, slot_provider, can_use_tools=not slot_name)
        return self._services.turns.run(request)

    def process_assist_turn(
        self, wav_bytes: bytes | None, text: str | None, want_audio: bool, slot: tuple[str, str]
    ) -> Iterator[TurnEvent]:
        """ARGOS への話しかけを処理する。slot は (name, provider) で、ツールで片付かないときに答えるエージェント。"""
        return self._services.turns.run(TurnRequest(wav_bytes, text, want_audio, *slot))

    def process_called_turn(
        self, wav_bytes: bytes | None, text: str | None, want_audio: bool, slot: tuple[str, str]
    ) -> Iterator[TurnEvent]:
        """端末で「アルゴス」と呼ばれて始まった発話を、呼びかけを確かめてから処理する。slot は (name, provider)。"""
        slot_name, slot_provider = slot
        request = TurnRequest(wav_bytes, text, want_audio, slot_name, slot_provider, is_wakeword_call=True)
        return self._services.turns.run(request)

    def relay_turn(self, text: str, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """チャットなどから届いた相談を、指定したスロットに頼む。答えは文だけで返す。"""
        request = TurnRequest(None, text, False, slot_name, slot_provider, can_use_tools=False, is_relayed=True)
        return self._services.turns.run(request)

    def observe_turn(self, text: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """端末に送信済みの回答を既存の履歴・読み上げ経路へ接続する。"""
        name = slot_name or self._parts.agent.current_name
        provider = slot_provider or self._parts.agent.current_provider
        with self._console.observation(name, provider) as is_owner:
            if not is_owner:
                # 同じスロットを開いたほかの画面が回収中。回答はその画面の処理で履歴に残る。
                log.info("端末からの送信はほかの画面が回収中のため見送ります: %s", name)
                return
            source = ObservedTerminalInput(text, self._console.observe(name, provider))
            yield from self._services.turns.run(TurnRequest(None, source, want_audio, name, provider))

    def background_turn(self, event_id: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """子の完了通知はスロットの入力状態や親ターンのロックを変更しない。"""
        if self._parts.auth.is_locked():
            yield {"event": "error", "message": "本人確認が必要です"}
            return
        try:
            with self._console.background(slot_name, slot_provider, event_id) as answer:
                text = background_text(answer)
                self._record_background_answer(event_id, (slot_name, slot_provider), text)
                yield from self._background_answer_events(text, runtime_slot_key(slot_name, slot_provider), want_audio)
        except (OSError, ValueError, RuntimeError):
            log.exception("子エージェント回答の回収に失敗しました")
            yield {"event": "error", "message": "子エージェント回答を回収できませんでした"}

    def _record_background_answer(self, event_id: str, slot: tuple[str, str], text: str) -> None:
        """子エージェントの回答を、Runner の回収と同じ ID で履歴へ1回だけ足して保存する。"""
        name, provider = slot
        dashboard = self._parts.dashboard
        message_id = "subagent-" + event_id
        if not any(item.get("id") == message_id for item in dashboard.slot_messages(name, provider)):
            message = {"id": message_id, "role": "assistant", "text": text, "streaming": False, "created_at": ""}
            dashboard.merge_slot_messages(name, provider, [message])
        self._services.save_history()

    def _background_answer_events(self, text: str, slot_key: str, want_audio: bool) -> Iterator[TurnEvent]:
        """子エージェントの回答を、文と音声（求められたとき）のイベントで返す。"""
        if want_audio:
            for kind, payload in self._parts.speech.synthesize_response_stream([text], slot_key):
                if kind == "text":
                    yield {"event": "text", "delta": str(payload)}
                elif isinstance(payload, bytes):
                    yield audio_event(payload)
        else:
            yield {"event": "text", "delta": text}
        yield {"event": "done", "text": text}

    def open_stream_turn(
        self, turn_id: str, slot: tuple[str, str], send_event: Callable[[TurnEvent], object]
    ) -> TerminalStreamTurn:
        """端末のストリーミングの発話を作る。slot は (name, provider)、省略は空文字。"""
        return TerminalStreamTurn(self._stream_ports(slot), turn_id, send_event)

    def open_called_turn(
        self,
        turn_id: str,
        slot: tuple[str, str],
        send_event: Callable[[TurnEvent], object],
        on_accepted: Callable[[], None],
    ) -> TerminalStreamTurn:
        """端末で「アルゴス」と呼ばれて始まった発話を作る。on_accepted は、母艦に譲らず端末が答えると決まったときに呼ぶ。"""
        parts = self._parts
        called = CalledTurn(parts.mothership_calls, parts.status, parts.call_acceptance.accepted_text, on_accepted)
        return TerminalStreamTurn(called.ports(self._stream_ports(slot)), turn_id, send_event)

    def is_resent_call_superseded(self, started_seconds_ago: float, ended_seconds_ago: float) -> bool:
        """まとめて送り直された呼びかけの発話を、話していた期間から母艦に譲ると決めたらTrueを返す。"""
        calls = self._parts.mothership_calls
        now = calls.now()
        return calls.supersedes(now - started_seconds_ago, now - ended_seconds_ago)

    def _stream_ports(self, slot: tuple[str, str]) -> TerminalStreamPorts:
        """端末のストリーミングの発話に、ARGOS 本体の機能を渡す。"""
        parts = self._parts
        token = parts.status.current_generation()
        slot_name, slot_provider = slot

        def open_stt(on_backchannel: Callable[[str, int], None]) -> SttStreamUtterance | None:
            """stt-gateway へ発話を送り始める。使えなければ None。"""
            if parts.stt_stream is None:
                return None
            try:
                return parts.stt_stream.open(parts.settings.audio.sample_rate, on_backchannel=on_backchannel)
            except Exception:
                log.exception("端末の発話を stt-gateway へ送り始められませんでした")
                return None

        def run_turn(transcript: str, first_reply: FirstReply | None) -> Iterator[TurnEvent]:
            """文字起こしを端末のターンとして進める。"""
            request = TurnRequest(None, transcript, True, slot_name, slot_provider, first_reply)
            return self._services.turns.run(request)

        # 端末でも話している最中の画面の消灯を解除する。
        parts.dashboard.wake_display()
        return TerminalStreamPorts(
            open_stt=open_stt,
            backchannel_audio=parts.backchannel.audio_for_terminal,
            run_turn=run_turn,
            claim_turn=parts.turn_ids.claim,
            show_status=lambda code: parts.status.set(token, code),
            finish_status=lambda: parts.status.finish(token),
            ack_timeout_seconds=parts.settings.stt.gateway_ack_timeout_seconds,
        )
