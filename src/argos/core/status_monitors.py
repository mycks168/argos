"""エージェントの利用枠・Wi-Fi・Bluetooth の状態を、定期的に取ってダッシュボードへ反映する。"""

from __future__ import annotations

import logging
import threading

from argos.core.periodic_monitor import PeriodicMonitor
from argos.services.agent.usage import AgentUsageProvider
from argos.services.bluetooth.devices import read_connected_bluetooth_types
from argos.services.dashboard.state import DashboardState
from argos.services.network import read_wifi_status

log = logging.getLogger(__name__)

# 利用枠を取りに行く間隔の下限（秒）。外部コマンドを短い間隔で呼びすぎないため。
MIN_USAGE_REFRESH_SECONDS = 10.0
# Wi-Fi の状態を取りに行く間隔の下限（秒）。
MIN_WIFI_REFRESH_SECONDS = 2.0
# Bluetooth の接続を確かめる間隔（秒）。
BLUETOOTH_REFRESH_SECONDS = 5.0


class AgentUsageMonitor:
    """設定したプロバイダの利用枠を取り、ダッシュボードへ出す。"""

    def __init__(self, usage: AgentUsageProvider, dashboard: DashboardState) -> None:
        """利用枠の取得役と、表示先を受け取る。"""
        self._usage = usage
        self._dashboard = dashboard

    def publish_pending(self) -> None:
        """まだ表示が無いプロバイダを、取得待ちとして先に出す。"""
        for provider in self._usage.providers:
            if self._dashboard.has_agent_usage(provider):
                continue
            self._dashboard.set_agent_usage(
                provider,
                {
                    "provider": provider.lower(),
                    "available": False,
                    "label": "取得待ち",
                    "five_hour": None,
                    "weekly": None,
                    "other_text": "",
                    "error": "",
                },
            )

    def refresh(self) -> None:
        """設定済みプロバイダの利用枠を取得してダッシュボードへ反映する。"""
        for provider in self._usage.providers:
            self._dashboard.set_agent_usage(provider, self._usage.fetch(provider).to_dict())

    def start(self, refresh_seconds: float, shutdown: threading.Event) -> PeriodicMonitor | None:
        """取得するプロバイダがあれば、定期的に取る見張りを起動して返す。"""
        if not self._usage.providers:
            return None
        interval = max(MIN_USAGE_REFRESH_SECONDS, refresh_seconds)
        monitor = PeriodicMonitor("agent-usage", interval, self.refresh, shutdown)
        monitor.start()
        return monitor


class DeviceStatusMonitor:
    """Wi-Fi と Bluetooth の接続状態を、ダッシュボードへ出す。"""

    def __init__(self, dashboard: DashboardState) -> None:
        """表示先を受け取る。"""
        self._dashboard = dashboard

    def refresh_wifi(self) -> None:
        """現在のWi-Fi状態をダッシュボード状態へ反映する。取れなければログに残して続ける。"""
        try:
            self._dashboard.set_wifi_status(read_wifi_status().to_dict())
        except Exception:
            log.exception("Wi-Fi状態の取得に失敗しました")

    def refresh_bluetooth(self) -> None:
        """OSが認識するBluetooth接続種別をダッシュボードへ反映する。取れなければログに残して続ける。"""
        try:
            self._dashboard.set_bluetooth_devices(read_connected_bluetooth_types())
        except Exception:
            log.exception("Bluetooth接続状態の取得に失敗しました")

    def start(self, wifi_refresh_seconds: float, shutdown: threading.Event) -> tuple[PeriodicMonitor, PeriodicMonitor]:
        """Wi-Fi と Bluetooth の見張りを起動して返す。"""
        wifi = PeriodicMonitor(
            "wifi-status", max(MIN_WIFI_REFRESH_SECONDS, wifi_refresh_seconds), self.refresh_wifi, shutdown
        )
        bluetooth = PeriodicMonitor("bluetooth-status", BLUETOOTH_REFRESH_SECONDS, self.refresh_bluetooth, shutdown)
        wifi.start()
        bluetooth.start()
        return wifi, bluetooth
