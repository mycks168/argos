"""Agent Runner で完了した未配信の応答を、会話の履歴と読み上げ待ちへ反映する。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from argos.config.agent_slot import runtime_slot_key
from argos.config.settings import Settings
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.periodic_monitor import PeriodicMonitor
from argos.core.slot_lookup import find_slot
from argos.services.agent.tmux.claude_client import ClaudeTmuxClient
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

# 未配信の応答を Runner へ確かめに行く間隔（秒）。
DELIVERY_POLL_SECONDS = 5.0
# 失敗の通知に載せるエラー文の上限（文字数）。
ERROR_NOTICE_MAX_CHARS = 300
# 子エージェントの回答の届け先。background_local は本体でも読み上げる。
BACKGROUND_TARGETS = frozenset({"background", "background_local"})


@dataclass(frozen=True)
class RunnerJob:
    """Runner から受け取った、配信を待つジョブ1件。"""

    job_id: str
    slot_name: str
    provider: str
    status: str = "completed"
    result: str = ""
    error: str = ""
    response_target: str = "local"
    generation: str = ""

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> RunnerJob:
        """Runner の JSON から、文字列にそろえたジョブを作る。"""
        return cls(
            job_id=str(payload.get("job_id", "")),
            slot_name=str(payload.get("slot_name", "")),
            provider=str(payload.get("provider", "")),
            status=str(payload.get("status", "")),
            result=str(payload.get("result", "")).strip(),
            error=str(payload.get("error", "")).strip(),
            response_target=str(payload.get("response_target", "local")),
            generation=str(payload.get("session_id", "")),
        )

    @property
    def slot_key(self) -> str:
        """ジョブのスロットキー。"""
        return runtime_slot_key(self.slot_name, self.provider)


@runtime_checkable
class RunnerJobSource(Protocol):
    """未配信のジョブを返し、配信済みにできる Runner の口。"""

    def list_undelivered(self) -> Sequence[object]:
        """未配信のジョブを返す。"""

    def mark_delivered(self, job_id: str) -> None:
        """ジョブを配信済みにする。"""


@dataclass(frozen=True)
class DeliveryPorts:
    """配信の結果を反映する先。"""

    dashboard: DashboardState
    pending: PendingSlotSpeech
    is_current_slot_key: Callable[[str], bool]
    start_pending_response: Callable[[], None]
    save_history: Callable[[], None]
    save_history_strict: Callable[[], None]


def matches_reply_generation(settings: Settings, name: str, provider: str, generation: str) -> bool:
    """会話をリセットした後に、前の会話の回答を新しい会話へ混ぜないため、世代が今と同じかを確かめる。"""
    slot = find_slot(settings, name, provider)
    if slot is None or slot.slot_type == "remote" or slot.execution_mode != "tmux":
        return False
    return ClaudeTmuxClient(settings, slot).saved_session_id == generation


class RunnerResultDelivery:
    """Runner の未配信ジョブを回収し、保存できたものだけを配信済みにする。"""

    def __init__(
        self,
        ports: DeliveryPorts,
        matches_generation: Callable[[str, str, str], bool],
    ) -> None:
        """反映する先と、会話の世代を確かめる関数を受け取る。"""
        self._ports = ports
        self._matches_generation = matches_generation

    def recover(self, source: RunnerJobSource) -> None:
        """一回分の未配信結果を、履歴保存後だけ既読にする。"""
        for payload in source.list_undelivered():
            if not isinstance(payload, Mapping):
                continue
            job = RunnerJob.from_payload(payload)
            if self._is_stale_background(job):
                log.info("以前の会話の後続回答を再生対象外にしました: job_id=%s", job.job_id)
                source.mark_delivered(job.job_id)
            elif job.status == "completed" and job.result:
                self.deliver_result(job)
                source.mark_delivered(job.job_id)
            elif job.status == "failed":
                self.deliver_error(job)
                source.mark_delivered(job.job_id)

    def _is_stale_background(self, job: RunnerJob) -> bool:
        """前の会話の世代に属する子エージェントの回答ならTrueを返す。"""
        if job.response_target not in BACKGROUND_TARGETS or not job.generation:
            return False
        return not self._matches_generation(job.slot_name, job.provider, job.generation)

    def deliver_result(self, job: RunnerJob) -> None:
        """Runnerで完了した応答を会話履歴と通知へ反映する。"""
        if job.response_target in BACKGROUND_TARGETS:
            self._deliver_background(job)
        elif job.response_target == "terminal":
            self._deliver_terminal(job)
        else:
            self._deliver_local(job)

    def _deliver_terminal(self, job: RunnerJob) -> None:
        """端末へ返せなかった応答を、読み上げずに画面の履歴だけへ反映する。"""
        dashboard = self._ports.dashboard
        if not dashboard.reconcile_runner_result(job.slot_name, job.provider, job.result):
            dashboard.add_message_to_slot(job.slot_name, job.provider, "assistant", job.result)
        if not self._ports.is_current_slot_key(job.slot_key):
            dashboard.set_slot_unread(job.slot_name, job.provider, True)
        dashboard.add_notification(
            f"{job.slot_name} 端末応答完了", "端末へ返せなかった応答を会話履歴に反映しました。", source="ARGOS"
        )
        log.info("Terminal向け未配信応答を画面だけへ反映しました: job_id=%s", job.job_id)
        self._ports.save_history()

    def _deliver_local(self, job: RunnerJob) -> None:
        """本体で頼んだ応答を履歴へ足し、今のスロットなら読み上げ、別のスロットなら未読にする。"""
        dashboard = self._ports.dashboard
        dashboard.add_message_to_slot(job.slot_name, job.provider, "assistant", job.result)
        self._ports.pending.put(job.slot_key, job.result)
        if self._ports.is_current_slot_key(job.slot_key):
            self._ports.start_pending_response()
        else:
            dashboard.set_slot_unread(job.slot_name, job.provider, True)
        dashboard.add_notification(
            f"{job.slot_name} 応答完了", "Runnerで完了した応答を会話履歴に反映しました。", source="ARGOS"
        )
        self._ports.save_history()
        log.info(
            "Agent Runner未配信応答を反映しました: job_id=%s slot=%s provider=%s",
            job.job_id,
            job.slot_name,
            job.provider,
        )

    def _deliver_background(self, job: RunnerJob) -> None:
        """後続回答の履歴IDをブラウザとそろえ、再回収でも表示を重ねない。"""
        dashboard = self._ports.dashboard
        message_id = "subagent-" + job.job_id
        messages = dashboard.slot_messages(job.slot_name, job.provider)
        has_message = any(item.get("id") == message_id for item in messages)
        if not has_message:
            message = {"id": message_id, "role": "assistant", "text": job.result, "streaming": False, "created_at": ""}
            dashboard.merge_slot_messages(job.slot_name, job.provider, [message])
            dashboard.set_slot_unread(job.slot_name, job.provider, not self._ports.is_current_slot_key(job.slot_key))
            dashboard.add_notification(f"{job.slot_name} 後続応答完了", "後から届いた回答を回収しました。", source="ARGOS")
            if job.response_target == "background_local":
                self._ports.pending.append(job.slot_key, job.result)
        # 保存に失敗したら例外のまま返し、配信済みにせず次の回収で保存し直す。
        self._ports.save_history_strict()

    def deliver_error(self, job: RunnerJob) -> None:
        """Runnerで失敗したジョブを通知へ反映する。端末向けは端末で知らせるので母艦では知らせない。"""
        if job.response_target == "terminal":
            log.info("Terminal向け未配信エラーの母艦通知を抑止しました: job_id=%s", job.job_id)
            return
        text = job.error or "Agent Runnerジョブに失敗しました"
        self._ports.dashboard.add_error_notification(f"{job.slot_name} Runner", text[:ERROR_NOTICE_MAX_CHARS])
        log.info(
            "Agent Runner未配信エラーを反映しました: job_id=%s slot=%s provider=%s",
            job.job_id,
            job.slot_name,
            job.provider,
        )


class RunnerDeliveryMonitor:
    """未配信の応答を定期的に回収し、手が空いていれば読み上げ待ちの応答を流す。"""

    def __init__(
        self,
        source: RunnerJobSource,
        delivery: RunnerResultDelivery,
        can_start_pending: Callable[[], bool],
        start_pending_response: Callable[[], None],
    ) -> None:
        """回収先・反映役と、読み上げを始めてよいかの判定・読み上げの開始を受け取る。"""
        self._source = source
        self._delivery = delivery
        self._can_start_pending = can_start_pending
        self._start_pending_response = start_pending_response

    def poll_once(self) -> None:
        """一回分を回収する。失敗してもログに残して次の回収を続ける。"""
        try:
            self._delivery.recover(self._source)
            if self._can_start_pending():
                self._start_pending_response()
        except Exception:
            log.exception("Agent Runner未配信ジョブの確認に失敗しました")

    def start(self, shutdown: threading.Event) -> PeriodicMonitor:
        """停止まで一定間隔で回収する見張りを起動して返す。"""
        monitor = PeriodicMonitor("agent-delivery", DELIVERY_POLL_SECONDS, self.poll_once, shutdown)
        monitor.start()
        return monitor
