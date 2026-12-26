"""ダッシュボードのサーバーが端末 API で呼ぶ、ARGOS 本体の口の型。"""

from __future__ import annotations

import queue
from collections.abc import Iterator
from typing import Protocol

from argos.services.agent.console.protocol import ConsoleCommand, ConsoleResponse
from argos.services.dashboard.terminal_stream_endpoint import (
    StreamTurnFactory,
    TurnEvent,
)


class TerminalGateway(StreamTurnFactory, Protocol):
    """端末 API（スロット・発話・通知・端末表示）の口。ARGOS 本体が実装する。"""

    def list_slots(self) -> dict[str, object]:
        """スロットの一覧と現在のスロットを返す。"""

    def next_slot(self) -> dict[str, object]:
        """次のスロットへ切り替え、切り替えたあとの一覧を返す。"""

    def previous_slot(self) -> dict[str, object]:
        """前のスロットへ切り替え、切り替えたあとの一覧を返す。"""

    def switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[TurnEvent]:
        """スロットを切り替え、案内と未読応答を端末向けのイベントで返す。"""

    def select_slot(self, name: str, provider: str) -> dict[str, object]:
        """指定スロットへ切り替え、切替後のスロット一覧を返す。"""

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[TurnEvent]:
        """指定スロットへ切り替え、未読応答を選んだ画面向けのイベントで返す。"""

    def slot_history(self, name: str, provider: str) -> dict[str, object]:
        """スロットの会話の履歴を返す。"""

    def progress_audio(self, asset_id: str) -> bytes | None:
        """進み具合を知らせる短い音声を返す。なければ None。"""

    def claim_turn_id(self, turn_id: str) -> bool:
        """発話 ID を受け取り済みにする。すでに受け取っていれば False。"""

    def use_terminal_speech(self) -> None:
        """ARGOS から鳴らす音を、通知を受け取れる端末へ向ける。"""

    def subscribe_notices(self) -> queue.Queue[TurnEvent]:
        """端末へ送る知らせの受け口を作る。"""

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

    def observe_turn(self, text: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """送信済み入力の回答を取得する。"""

    def background_turn(self, event_id: str, want_audio: bool, slot_name: str, slot_provider: str) -> Iterator[TurnEvent]:
        """通常入力と独立して子の完了回答を取得する。"""

    def console_request(self, command: ConsoleCommand) -> ConsoleResponse:
        """端末表示の操作（開く・読む・書く・大きさを変える・閉じる）を行う。"""

    def close_console(self) -> None:
        """端末表示の接続をすべて閉じる。"""
