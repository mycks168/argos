"""Runner の未配信の応答を回収する部品のテスト。"""

from __future__ import annotations

import threading
from unittest.mock import Mock

import pytest
from test_app import _settings

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.core import runner_delivery
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.runner_delivery import (
    DELIVERY_POLL_SECONDS,
    ERROR_NOTICE_MAX_CHARS,
    DeliveryPorts,
    RunnerDeliveryMonitor,
    RunnerJob,
    RunnerResultDelivery,
    matches_reply_generation,
)
from argos.services.dashboard.state import DashboardState


def _delivery(is_current: bool = True) -> tuple[RunnerResultDelivery, DashboardState, Mock]:
    """反映先をそろえた配信役と、表示状態・保存の記録を返す。"""
    dashboard = DashboardState()
    save = Mock()
    ports = DeliveryPorts(
        dashboard=dashboard,
        pending=PendingSlotSpeech(),
        is_current_slot_key=lambda _key: is_current,
        start_pending_response=Mock(),
        save_history=save,
        save_history_strict=save,
    )
    return RunnerResultDelivery(ports, lambda *_arguments: True), dashboard, save


def test_job_is_read_from_runner_payload():
    """Runner の JSON を、前後の空白を落とした文字列のジョブにする。"""
    job = RunnerJob.from_payload(
        {"job_id": 1, "slot_name": "作業", "provider": "codex", "status": "completed", "result": " 答え ",
         "error": "", "session_id": "g1"}
    )
    assert (job.job_id, job.result, job.generation, job.response_target) == ("1", "答え", "g1", "local")
    assert job.slot_key == "codex\0作業"


def test_recover_skips_non_objects_and_marks_each_kind():
    """オブジェクトでないものは飛ばし、完了・失敗は反映してから配信済みにする。進行中は触らない。"""
    delivery, dashboard, _save = _delivery()
    source = Mock()
    source.list_undelivered.return_value = [
        "壊れた行",
        {"job_id": "a", "slot_name": "作業", "provider": "codex", "status": "completed", "result": "答え"},
        {"job_id": "b", "slot_name": "作業", "provider": "codex", "status": "failed", "error": "失敗"},
        {"job_id": "c", "slot_name": "作業", "provider": "codex", "status": "running"},
    ]

    delivery.recover(source)

    assert [call.args[0] for call in source.mark_delivered.call_args_list] == ["a", "b"]
    assert dashboard.snapshot()["notifications"][-1]["source"] == "作業 Runner"


def test_error_text_is_shortened_and_terminal_errors_are_quiet():
    """エラー文は上限で切り、端末向けの失敗は母艦の通知に出さない。"""
    delivery, dashboard, _save = _delivery()
    delivery.deliver_error(RunnerJob("a", "作業", "codex", status="failed", error="x" * (ERROR_NOTICE_MAX_CHARS + 5)))
    assert len(dashboard.snapshot()["notifications"][-1]["text"]) == ERROR_NOTICE_MAX_CHARS
    count = len(dashboard.snapshot()["notifications"])

    delivery.deliver_error(RunnerJob("b", "作業", "codex", status="failed", response_target="terminal"))

    assert len(dashboard.snapshot()["notifications"]) == count
    delivery.deliver_error(RunnerJob("c", "作業", "codex", status="failed"))
    assert dashboard.snapshot()["notifications"][-1]["text"] == "Agent Runnerジョブに失敗しました"


def test_terminal_result_marks_other_slot_unread():
    """端末向けの応答が別のスロットなら、未読にする。"""
    delivery, dashboard, save = _delivery(is_current=False)
    dashboard.set_slots([("作業", "codex", "")])

    delivery.deliver_result(RunnerJob("a", "作業", "codex", result="答え", response_target="terminal"))

    assert dashboard.snapshot()["slots"][0]["unread"] is True
    save.assert_called_once()


def test_background_result_from_current_slot_is_read():
    """今のスロットに届いた子エージェントの回答は、未読にしない。"""
    delivery, dashboard, _save = _delivery(is_current=True)
    dashboard.set_slots([("作業", "codex", "")])

    delivery.deliver_result(RunnerJob("a", "作業", "codex", result="答え", response_target="background"))

    assert dashboard.snapshot()["slots"][0]["unread"] is False


@pytest.mark.parametrize(
    ("slot", "saved_id", "expected"),
    [
        (None, "g1", False),
        (AgentSlot("作業", "claude", "", slot_type="remote", remote_url="https://x", remote_token="t"), "g1", False),
        (AgentSlot("作業", "claude", "", execution_mode="process"), "g1", False),
        (AgentSlot("作業", "claude", "", execution_mode="tmux"), "g1", True),
        (AgentSlot("作業", "claude", "", execution_mode="tmux"), "g0", False),
    ],
)
def test_reply_generation_matches_only_current_tmux_session(monkeypatch, slot, saved_id, expected):
    """tmux で動くスロットで、保存してある世代が同じときだけ今の会話とみなす。"""

    class FakeClient:
        """保存済みの世代だけを返す。"""

        def __init__(self, settings, slot):
            """世代を決める。"""
            self.saved_session_id = saved_id

    monkeypatch.setattr(runner_delivery, "ClaudeTmuxClient", FakeClient)
    slots = (slot,) if slot is not None else ()
    settings = Settings(**{**_settings().__dict__, "agent_slots": slots})

    assert matches_reply_generation(settings, "作業", "claude", "g1") is expected


def test_monitor_starts_pending_only_when_allowed_and_survives_errors(caplog):
    """回収のあと、読み上げてよいときだけ預かった応答を流す。回収に失敗しても止まらない。"""
    delivery, _dashboard, _save = _delivery()
    source = Mock()
    source.list_undelivered.return_value = []
    start = Mock()

    RunnerDeliveryMonitor(source, delivery, lambda: True, start).poll_once()
    RunnerDeliveryMonitor(source, delivery, lambda: False, start).poll_once()
    assert start.call_count == 1

    source.list_undelivered.side_effect = RuntimeError("接続できません")
    RunnerDeliveryMonitor(source, delivery, lambda: True, start).poll_once()
    assert "Agent Runner未配信ジョブの確認に失敗しました" in caplog.text


def test_monitor_starts_periodic_polling(monkeypatch):
    """決まった間隔で回収する見張りを起動する。"""
    started = []

    class RecordingMonitor:
        """起動された見張りを記録する。"""

        def __init__(self, name, interval_seconds, refresh, shutdown):
            """名前と間隔を覚える。"""
            self.args = (name, interval_seconds)

        def start(self):
            """起動を記録する。"""
            started.append(self.args)

    monkeypatch.setattr(runner_delivery, "PeriodicMonitor", RecordingMonitor)
    delivery, _dashboard, _save = _delivery()

    RunnerDeliveryMonitor(Mock(), delivery, lambda: True, Mock()).start(threading.Event())

    assert started == [("agent-delivery", DELIVERY_POLL_SECONDS)]
