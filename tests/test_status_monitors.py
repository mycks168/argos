"""利用枠・Wi-Fi・Bluetooth の見張りのテスト。"""

from __future__ import annotations

import threading

import pytest

from argos.core import status_monitors
from argos.core.status_monitors import (
    BLUETOOTH_REFRESH_SECONDS,
    MIN_USAGE_REFRESH_SECONDS,
    MIN_WIFI_REFRESH_SECONDS,
    AgentUsageMonitor,
    DeviceStatusMonitor,
)
from argos.services.agent.usage import AgentUsageSnapshot
from argos.services.dashboard.state import DashboardState
from argos.services.network import WifiStatus


class FakeUsage:
    """決まった利用枠を返す取得役。"""

    def __init__(self, providers: set[str]) -> None:
        """取得するプロバイダを受け取る。"""
        self.providers = providers

    def fetch(self, provider: str) -> AgentUsageSnapshot:
        """利用できる状態の利用枠を返す。"""
        return AgentUsageSnapshot(provider=provider, available=True, label="利用可")


class RecordingMonitor:
    """起動された見張りの名前と間隔を記録する。"""

    started: list[tuple[str, float]] = []

    def __init__(self, name, interval_seconds, refresh, shutdown) -> None:
        """名前と間隔を覚える。"""
        self.name = name
        self.interval_seconds = interval_seconds

    def start(self) -> None:
        """起動を記録する。"""
        RecordingMonitor.started.append((self.name, self.interval_seconds))


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """見張りを起動せずに記録だけする。"""
    RecordingMonitor.started = []
    monkeypatch.setattr(status_monitors, "PeriodicMonitor", RecordingMonitor)
    return RecordingMonitor.started


def test_usage_pending_is_published_only_for_missing_providers():
    """取得待ちは、まだ表示の無いプロバイダにだけ出す。"""
    dashboard = DashboardState()
    monitor = AgentUsageMonitor(FakeUsage({"codex", "claude"}), dashboard)
    dashboard.set_agent_usage("claude", {"provider": "claude", "label": "取得済み"})

    monitor.publish_pending()

    usage = dashboard.snapshot()["agent_usage"]["providers"]
    assert usage["codex"]["label"] == "取得待ち"
    assert usage["claude"]["label"] == "取得済み"


def test_usage_refresh_writes_snapshots():
    """取得した利用枠をそのまま表示へ出す。"""
    dashboard = DashboardState()
    AgentUsageMonitor(FakeUsage({"codex"}), dashboard).refresh()

    assert dashboard.snapshot()["agent_usage"]["providers"]["codex"]["label"] == "利用可"


def test_usage_monitor_starts_only_with_providers(recorded):
    """プロバイダが無ければ起動せず、あれば下限より短い間隔にしない。"""
    shutdown = threading.Event()
    assert AgentUsageMonitor(FakeUsage(set()), DashboardState()).start(60, shutdown) is None
    assert AgentUsageMonitor(FakeUsage({"codex"}), DashboardState()).start(1, shutdown) is not None
    assert recorded == [("agent-usage", MIN_USAGE_REFRESH_SECONDS)]


def test_device_status_refreshes_wifi_and_bluetooth(monkeypatch):
    """Wi-Fi と Bluetooth の状態を表示へ出す。"""
    monkeypatch.setattr(status_monitors, "read_wifi_status", lambda: WifiStatus(True, "wlan0", "home", 70, -50))
    monkeypatch.setattr(status_monitors, "read_connected_bluetooth_types", lambda: ["keyboard"])
    dashboard = DashboardState()
    monitor = DeviceStatusMonitor(dashboard)

    monitor.refresh_wifi()
    monitor.refresh_bluetooth()

    snapshot = dashboard.snapshot()
    assert snapshot["network"]["wifi"]["ssid"] == "home"
    assert snapshot["bluetooth_devices"] == ["keyboard"]


def test_device_status_failures_are_logged(monkeypatch, caplog):
    """取れなかったときは、ログに残して表示はそのままにする。"""

    def broken():
        """取得の失敗を再現する。"""
        raise OSError("nmcli")

    monkeypatch.setattr(status_monitors, "read_wifi_status", broken)
    monkeypatch.setattr(status_monitors, "read_connected_bluetooth_types", broken)
    monitor = DeviceStatusMonitor(DashboardState())

    monitor.refresh_wifi()
    monitor.refresh_bluetooth()

    assert "Wi-Fi状態の取得に失敗しました" in caplog.text
    assert "Bluetooth接続状態の取得に失敗しました" in caplog.text


def test_device_status_monitor_starts_both(recorded):
    """Wi-Fi は下限より短い間隔にせず、Bluetooth は決まった間隔で見る。"""
    DeviceStatusMonitor(DashboardState()).start(0.5, threading.Event())

    assert recorded == [("wifi-status", MIN_WIFI_REFRESH_SECONDS), ("bluetooth-status", BLUETOOTH_REFRESH_SECONDS)]
