"""スキルの操作が共通で使う、結果の型と実行時の設定の読み口。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import app_client
import trip_state
from app_client import AppCommand, CommandResult
from trip_state import Trip, Trips


@dataclass(frozen=True)
class Outcome:
    """操作の結果と、読み上げる文。"""

    ok: bool
    speech: str


@dataclass(frozen=True)
class Context:
    """実行時の設定の読み口。"""

    environ: Mapping[str, str]

    @property
    def state_path(self) -> Path:
        """ナビの状態のファイル。"""
        return trip_state.state_path(self.environ)

    def load_trips(self) -> Trips:
        """Google マップと車のナビ、それぞれのナビ。"""
        return trip_state.load(self.state_path)

    def load_trip(self) -> Trip:
        """最後に使った方のナビ。"""
        return self.load_trips().current

    def save_trips(self, trips: Trips) -> None:
        """ナビの状態を残す。"""
        trip_state.save(self.state_path, trips)

    def request(self, command: AppCommand, timeout_seconds: float = app_client.TIMEOUT_SECONDS) -> CommandResult:
        """アプリへ指示を送り、応答をそのまま返す。"""
        return app_client.send(app_client.load_endpoint(self.environ), command, timeout_seconds)

    def send(self, command: AppCommand, success: str, action: str) -> Outcome:
        """アプリへ指示を送り、できなかったときは理由を添える。"""
        result = self.request(command)
        if result.ok:
            return Outcome(True, success)
        return Outcome(False, f"{action}できなかったよ。{result.reason}")
