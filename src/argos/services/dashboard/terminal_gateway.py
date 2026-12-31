"""ダッシュボードのサーバーが端末 API で呼ぶ、ARGOS 本体の口の型。"""

from __future__ import annotations

import queue
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Protocol

from argos.services.agent.console.protocol import ConsoleCommand, ConsoleResponse
from argos.services.dashboard.terminal_stream_endpoint import (
    StreamTurn,
    StreamTurnFactory,
    TurnEvent,
)


class TerminalGateway(StreamTurnFactory, Protocol):
    """端末 API（スロット・発話・通知・端末表示）の口。ARGOS 本体が実装する。"""

    def list_slots(self) -> dict[str, object]:
        """スロットの一覧と現在のスロットを返す。"""

    def next_slot(self, *, keeps_unread: bool = False) -> dict[str, object]:
        """次のスロットへ切り替え、切り替えたあとの一覧を返す。keeps_unread なら未読応答を鳴らさずに残す。"""

    def previous_slot(self, *, keeps_unread: bool = False) -> dict[str, object]:
        """前のスロットへ切り替え、切り替えたあとの一覧を返す。keeps_unread なら未読応答を鳴らさずに残す。"""

    def switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[TurnEvent]:
        """スロットを切り替え、案内と未読応答を端末向けのイベントで返す。"""

    def select_slot(self, name: str, provider: str, *, keeps_unread: bool = False) -> dict[str, object]:
        """指定スロットへ切り替え、切替後のスロット一覧を返す。keeps_unread なら未読応答を残す。"""

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[TurnEvent]:
        """指定スロットへ切り替え、未読応答を選んだ画面向けのイベントで返す。"""

    def slot_history(self, name: str, provider: str) -> dict[str, object]:
        """スロットの会話の履歴を返す。"""

    def progress_audio(self, asset_id: str) -> bytes | None:
        """進み具合を知らせる短い音声を返す。なければ None。"""

    def claim_turn_id(self, turn_id: str) -> bool:
        """発話 ID を受け取り済みにする。すでに受け取っていれば False。"""

    def open_called_turn(
        self,
        turn_id: str,
        slot: tuple[str, str],
        send_event: Callable[[TurnEvent], object],
        on_accepted: Callable[[], None],
    ) -> StreamTurn:
        """端末で「アルゴス」と呼ばれて始まった発話を作る。on_accepted は、端末が答えると決まったときに呼ぶ。"""

    def is_resent_call_superseded(self, started_seconds_ago: float, ended_seconds_ago: float) -> bool:
        """まとめて送り直された呼びかけの発話を、母艦に譲るなら True。話していた期間を、今から何秒前かで渡す。"""

    def use_terminal_speech(self) -> None:
        """ARGOS から鳴らす音を、通知を受け取れる端末へ向ける。"""

    def subscribe_notices(self, last_notice_id: int | None = None) -> queue.Queue[TurnEvent]:
        """端末へ送る知らせの受け口を作る。last_notice_id は、端末が最後に受け取った知らせの番号。"""

    def unsubscribe_notices(self, listener: queue.Queue[TurnEvent]) -> None:
        """知らせの受け口を外す。"""

    def process_turn(
        self,
        wav_bytes: bytes | None = None,
        *,
        text: str | None = None,
        want_audio: bool = True,
        slot_name: str = "",
        slot_provider: str = "",
    ) -> Iterator[TurnEvent]:
        """入力を送信して会話イベントを生成する。"""

    def process_assist_turn(
        self, wav_bytes: bytes | None, text: str | None, want_audio: bool, slot: tuple[str, str]
    ) -> Iterator[TurnEvent]:
        """ARGOS への話しかけを処理する。slot は (name, provider) で、ツールで片付かないときに答えるエージェント。"""

    def process_called_turn(
        self, wav_bytes: bytes | None, text: str | None, want_audio: bool, slot: tuple[str, str]
    ) -> Iterator[TurnEvent]:
        """「アルゴス」と呼ばれて始まった発話を、呼びかけを確かめてから送信する。slot は (name, provider)。"""

    def relay_turn(self, text: str, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """チャットなどから届いた相談を、指定したスロットに頼む。"""

    def observe_turn(self, text: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """送信済み入力の回答を取得する。"""

    def background_turn(self, event_id: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """通常入力と独立して子の完了回答を取得する。"""

    def console_request(self, command: ConsoleCommand) -> ConsoleResponse:
        """端末表示の操作（開く・読む・書く・大きさを変える・閉じる）を行う。"""

    def close_console(self) -> None:
        """端末表示の接続をすべて閉じる。"""


@dataclass(frozen=True)
class CalledTurnFactory:
    """「アルゴス」と呼ばれて始まった発話を作る口。"""

    terminal: TerminalGateway
    on_accepted: Callable[[], None]

    def open_stream_turn(
        self, turn_id: str, slot: tuple[str, str], send_event: Callable[[TurnEvent], object]
    ) -> StreamTurn:
        """母艦に譲ることのある発話を作る。"""
        return self.terminal.open_called_turn(turn_id, slot, send_event, self.on_accepted)
