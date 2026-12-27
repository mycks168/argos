"""定義済みスロットだけを端末へ接続する登録簿。"""

from __future__ import annotations

import base64
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Protocol

from argos.config.agent_slot import AgentSlot, runtime_slot_key
from argos.config.agent_slot_options import is_tmux_provider
from argos.config.settings import Settings
from argos.services.agent.console.protocol import (
    CloseConsole,
    ConnectionId,
    ConsoleAck,
    ConsoleCommand,
    ConsoleOpened,
    ConsoleRead,
    ConsoleResponse,
    OpenConsole,
    ReadConsole,
    ResizeConsole,
    WriteConsole,
)
from argos.services.agent.console.remote import RemoteConsole, remote_execution_mode
from argos.services.agent.console.terminal_pty import TerminalPty
from argos.services.agent.remote_argos import RemoteArgosClient
from argos.services.agent.tmux.claude_client import ClaudeTmuxClient
from argos.services.agent.tmux.claude_session import run_tmux
from argos.services.agent.tmux.transport import TerminalSize

MAX_CONNECTIONS = 16
REMOTE_MODE_CACHE_SECONDS = 60
# 文字を打って送った画面が、回答の回収（観測ターン）を申し出るまで待つ秒数。
# 打った画面は書き込みの完了ですぐに申し出るので、数秒あれば足りる。過ぎたら、ほかの画面にも回収を任せる。
SUBMITTER_PRIORITY_SECONDS = 10.0
# 端末で送信を確定するキー（Enter）。
SUBMIT_KEY = b"\r"


class ConsoleConnection(Protocol):
    """ローカルとリモートの端末搬送を同じ契約で扱う。"""

    @property
    def is_closed(self) -> bool:
        """接続が終了しているか返す。"""

    def read(self, offset: int) -> ConsoleRead:
        """端末出力を返す。"""

    def write(self, data: bytes) -> None:
        """生のキー入力を送る。"""

    def resize(self, size: TerminalSize) -> None:
        """端末の寸法を変更する。"""

    def close(self) -> None:
        """エージェントを終了させず切断する。"""


@dataclass
class LocalConsole:
    """会話の排他制御とPTYを結び付ける。"""

    terminal: TerminalPty
    client: ClaudeTmuxClient

    @property
    def is_closed(self) -> bool:
        """PTYの終了を返す。"""
        return self.terminal.is_closed

    def read(self, offset: int) -> ConsoleRead:
        """UTF-8途中の切断を壊さない形式へ変換する。"""
        chunk = self.terminal.read(offset)
        return ConsoleRead(chunk.offset, base64.b64encode(chunk.data).decode("ascii"), chunk.is_closed,
                           self.client.has_pending_manual_turn(), self.client.background_ids())

    def write(self, data: bytes) -> None:
        """音声処理中には生のキー入力を混入させない。"""
        self.client.console_input(data, lambda: self.terminal.write(data))

    def resize(self, size: TerminalSize) -> None:
        """実attachクライアントの寸法を更新する。"""
        self.terminal.resize(size)

    def close(self) -> None:
        """attachだけを切断する。"""
        self.terminal.close()


class ConsoleRegistry:
    """認証済みAPIに渡す接続IDを管理する。"""

    def __init__(self, settings: Settings) -> None:
        """任意のsession名ではなく定義済みスロットを操作対象にする。"""
        self._settings = settings
        self._connections: dict[ConnectionId, ConsoleConnection] = {}
        self._lock = threading.Lock()
        self._remote_modes: dict[str, tuple[float, str]] = {}
        self._connection_slots: dict[ConnectionId, str] = {}
        # 端末からの送信の回答を回収中のスロット。同じスロットを複数の画面で開いても、回収は1つにする。
        self._observing_slots: set[str] = set()
        # スロットごとに、最後に文字を送った画面と、その時刻。打った画面に回収を任せるために使う。
        self._submitters: dict[str, tuple[ConnectionId, float]] = {}

    def execution_mode(self, name: str, provider: str) -> str:
        """接続先の旧版互換性を維持しながら表示方式を取得する。"""
        slot = self._find_slot(name, provider)
        mode = slot.execution_mode
        if slot.slot_type == "remote":
            key = runtime_slot_key(name, provider)
            cached = self._remote_modes.get(key)
            if cached is None or time.monotonic() - cached[0] > REMOTE_MODE_CACHE_SECONDS:
                cached = (time.monotonic(), remote_execution_mode(slot))
                self._remote_modes[key] = cached
            mode = cached[1]
        return mode

    def execute(self, command: ConsoleCommand) -> ConsoleResponse:
        """スキーマで検証済みの操作だけを実行する。"""
        if isinstance(command, OpenConsole):
            return self._open(command)
        with self._lock:
            connection = self._connections.get(command.connection_id)
        if connection is None:
            raise KeyError("端末接続がありません。再接続してください")
        return self._execute_connected(command, connection)

    def close(self) -> None:
        """ARGOS終了時にPTYだけを回収する。"""
        with self._lock:
            connections = list(self._connections.values())
            self._connections.clear()
            self._connection_slots.clear()
        for connection in connections:
            connection.close()

    @contextmanager
    def observation(self, name: str, provider: str) -> Iterator[bool]:
        """このスロットの回答の回収を引き受けられたかを返し、抜けるときに手放す。

        ほかの画面がすでに回収中なら False を返す。回答は回収した側が履歴に残し、全画面へ配られる。
        """
        key = runtime_slot_key(name, provider)
        with self._lock:
            is_owner = key not in self._observing_slots
            self._observing_slots.add(key)
        try:
            yield is_owner
        finally:
            if is_owner:
                with self._lock:
                    self._observing_slots.discard(key)
                    self._submitters.pop(key, None)

    def observe(self, name: str, provider: str) -> Iterable[str]:
        """既に端末から送ったターンを、会話・読み上げ経路へ接続する。"""
        slot = self._find_slot(name, provider)
        if self.execution_mode(name, provider) != "tmux":
            raise ValueError("このスロットに端末からの送信はありません")
        if slot.slot_type == "remote":
            yield from RemoteArgosClient(self._settings, slot).observe_stream()
        else:
            yield from ClaudeTmuxClient(self._settings, slot).observe_stream()

    @contextmanager
    def background(self, name: str, provider: str, event_id: str) -> Iterator[str]:
        """子の回答回収を、通常入力や親の完了待ちから独立させる。"""
        slot = self._find_slot(name, provider)
        if self.execution_mode(name, provider) != "tmux":
            raise ValueError("このスロットは子の回答回収に未対応です")
        if slot.slot_type == "remote":
            yield "".join(RemoteArgosClient(self._settings, slot).background_stream(event_id))
        else:
            with ClaudeTmuxClient(self._settings, slot).background_answer(event_id) as answer:
                yield answer

    def _execute_connected(self, command: ReadConsole | WriteConsole | ResizeConsole | CloseConsole, connection: ConsoleConnection) -> ConsoleResponse:
        """読込をロック外で待ち、入力や他スロットを停止させない。"""
        if isinstance(command, ReadConsole):
            return self._hide_observed_pending_turn(command.connection_id, connection.read(command.offset))
        if isinstance(command, WriteConsole):
            if SUBMIT_KEY in command.data:
                # 書き込む前に覚える。送信の直後に読んだほかの画面へ、回収待ちを見せないため。
                self._note_submitter(command.connection_id)
            connection.write(command.data)
        elif isinstance(command, ResizeConsole):
            connection.resize(command.size)
        else:
            with self._lock:
                self._connections.pop(command.connection_id, None)
                self._connection_slots.pop(command.connection_id, None)
                self._submitters = {key: value for key, value in self._submitters.items() if value[0] != command.connection_id}
            connection.close()
        return ConsoleAck()

    def _note_submitter(self, connection_id: ConnectionId) -> None:
        """この画面が、つないでいるスロットへ文字を送ったことを覚える。"""
        with self._lock:
            key = self._connection_slots.get(connection_id)
            if key is not None:
                self._submitters[key] = (connection_id, time.monotonic())

    def _hide_observed_pending_turn(self, connection_id: ConnectionId, read: ConsoleRead) -> ConsoleRead:
        """回収待ちを、回収を任せる画面にだけ伝える。

        回収中のスロットでは、どの画面にも伝えない（観測ターンを送り直させない）。
        ある画面が文字を送った直後は、その画面にだけ伝える。ほかの画面が先に回収して、打っていない画面で鳴るのを防ぐ。
        """
        if not read.has_pending_turn:
            return read
        with self._lock:
            key = self._connection_slots.get(connection_id)
            is_hidden = key in self._observing_slots or self._is_left_to_submitter(key, connection_id)
        return replace(read, has_pending_turn=False) if is_hidden else read

    def _is_left_to_submitter(self, key: str | None, connection_id: ConnectionId) -> bool:
        """ほかの画面が送った直後で、回収をその画面に任せるべきかを返す。ロックを持って呼ぶ。"""
        submitter = self._submitters.get(key) if key is not None else None
        if submitter is None:
            return False
        submitter_id, submitted_at = submitter
        return submitter_id != connection_id and time.monotonic() - submitted_at < SUBMITTER_PRIORITY_SECONDS

    def _open(self, command: OpenConsole) -> ConsoleOpened:
        """未知のセッションや従来スロットをシェルとして開かない。"""
        slot = self._find_slot(command.name, command.provider)
        with self._lock:
            self._connections = {key: value for key, value in self._connections.items() if not value.is_closed}
            self._connection_slots = {key: value for key, value in self._connection_slots.items() if key in self._connections}
            if len(self._connections) >= MAX_CONNECTIONS:
                raise RuntimeError("端末接続数の上限に達しています")
            connection: ConsoleConnection
            if slot.slot_type == "remote":
                connection = RemoteConsole(slot, command.size)
            else:
                if slot.execution_mode != "tmux" or not is_tmux_provider(slot.provider):
                    raise ValueError("このスロットはtmux方式ではありません")
                client = ClaudeTmuxClient(self._settings, slot)
                target = client.terminal_target()
                run_tmux(["set-option", "-t", target.pane_id, "prefix", "None"])
                run_tmux(["set-option", "-t", target.pane_id, "prefix2", "None"])
                run_tmux(["set-window-option", "-t", target.pane_id, "window-size", "latest"])
                terminal = TerminalPty(("tmux", "attach-session", "-t", f"={target.session_name}"), command.size)
                connection = LocalConsole(terminal, client)
            connection_id = ConnectionId(str(uuid.uuid4()))
            self._connections[connection_id] = connection
            self._connection_slots[connection_id] = runtime_slot_key(command.name, command.provider)
            return ConsoleOpened(connection_id)

    def _find_slot(self, name: str, provider: str) -> AgentSlot:
        """URLやsession名を利用者入力から組み立てない。"""
        slot = next((slot for slot in self._settings.agent.slots if (slot.name, slot.provider) == (name, provider)), None)
        if slot is None:
            raise ValueError("定義されたスロットが見つかりません")
        return slot
