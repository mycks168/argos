"""HDMI ダッシュボードへ表示する状態の管理。"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy

from argos.config.agent_slot import runtime_slot_key
from argos.services.dashboard.change_feed import ChangeFeed
from argos.services.dashboard.conversation_log import ConversationLog
from argos.services.dashboard.dashboard_conversions import (
    message_identity,
    wifi_from_status,
)
from argos.services.dashboard.dashboard_models import (
    AgentInfo,
    AudioInfo,
    Capabilities,
    DisplayActivity,
    Message,
    MicrophoneInfo,
    NetworkInfo,
    Notification,
    NotificationLook,
    NotificationSpeech,
    OverlayContent,
    Snapshot,
    StatusInfo,
)
from argos.services.dashboard.dashboard_time import now_iso
from argos.services.dashboard.notification_board import NotificationBoard
from argos.services.dashboard.overlay_stacks import OverlayStacks
from argos.services.dashboard.slot_roster import SlotRoster
from argos.services.dashboard.status_labels import status_label
from argos.value_types.json_types import JsonObject

# 保存済みの会話履歴。設定から外したスロットの分は、形を確かめずにそのまま持ち回る。
StoredHistories = Mapping[str, Sequence[Mapping[str, object]]]

log = logging.getLogger(__name__)


class DashboardState:
    """会話、通知、ARGOS状態をスレッドセーフに保持する。"""

    def __init__(self, max_messages: int = 60, max_notifications: int = 30) -> None:
        """保持件数と初期状態を設定する。"""
        self._lock = threading.Lock()
        self._conversations = ConversationLog(max_messages)
        self._board = NotificationBoard(max_notifications)
        self._overlays = OverlayStacks()
        # 通知が追加されたときに呼ぶ関数（読み上げなど）。ロックの外で呼ぶ。
        self._notification_listeners: list[Callable[[Notification], object]] = []
        self._changes = ChangeFeed()
        self._status: StatusInfo = {"code": "ready", "label": status_label("ready"), "updated_at": now_iso()}
        self._agent: AgentInfo = {"name": "", "provider": "", "usage_provider": "", "updated_at": now_iso()}
        self._roster = SlotRoster()
        self._audio: AudioInfo = {"muted": False, "volume": 0, "updated_at": now_iso()}
        self._microphone: MicrophoneInfo = {"enabled": True, "updated_at": now_iso()}
        self._network: NetworkInfo = {"wifi": wifi_from_status({}, now_iso())}
        self._bluetooth_devices: list[str] = []
        self._agent_usage: dict[str, JsonObject] = {}
        self._display_activity: DisplayActivity = {"sequence": 0, "updated_at": now_iso()}
        self._capabilities: Capabilities = {"conversation_memory": False}

    def snapshot(self) -> Snapshot:
        """現在の表示状態をコピーして返す。"""
        with self._lock:
            usage_provider = (self._agent["usage_provider"] or self._agent["provider"]).lower()
            return {
                "revision": self._changes.revision,
                "status": deepcopy(self._status),
                "agent": deepcopy(self._agent),
                "slots": self._roster.items(),
                "agent_usage": {
                    "current": deepcopy(self._agent_usage.get(usage_provider)),
                    "providers": deepcopy(self._agent_usage),
                },
                "audio": deepcopy(self._audio),
                "microphone": deepcopy(self._microphone),
                "network": deepcopy(self._network),
                "bluetooth_devices": self._bluetooth_devices.copy(),
                "center_alert": deepcopy(self._board.center_alert),
                "overlay": deepcopy(self._overlays.state),
                "display_activity": deepcopy(self._display_activity),
                "capabilities": deepcopy(self._capabilities),
                "messages": self._conversations.current_messages(),
                "notifications": self._board.items(),
                "slot_stacks": self._overlays.stacks(),
            }

    def set_status(self, code: str, label: str) -> None:
        """ARGOSの動作状態を更新する。"""
        with self._lock:
            self._status = {"code": code, "label": label, "updated_at": now_iso()}
            self._publish_locked()

    def status_code(self) -> str:
        """現在の動作状態コードを返す。"""
        with self._lock:
            return self._status["code"]

    def set_agent(self, name: str, provider: str, model: str = "", usage_provider: str = "") -> None:
        """現在のエージェントスロット表示を更新する。"""
        with self._lock:
            self._conversations.select(runtime_slot_key(name, provider))
            self._roster.activate(self._ensure_slot_locked(name, provider))
            self._agent = {
                "name": name,
                "provider": provider,
                "model": model,
                "usage_provider": usage_provider.strip().lower() or provider.strip().lower(),
                "updated_at": now_iso(),
            }
            self._publish_locked()

    def set_slots(self, slots: list[tuple[str, str] | tuple[str, str, str]]) -> None:
        """表示するエージェントスロット一覧を設定する。"""
        with self._lock:
            for slot in slots:
                name, provider = slot[:2]
                key = self._ensure_slot_locked(name, provider)
                self._roster.set_model(key, slot[2] if len(slot) > 2 else "")
            self._publish_locked()

    def hide_slots(self, slots: list[tuple[str, str]]) -> None:
        """名前と provider で指定したスロットを、画面にも応答完了の知らせにも出さないようにする。"""
        with self._lock:
            for name, provider in slots:
                self._roster.hide(self._ensure_slot_locked(name, provider))
            self._publish_locked()

    def notify_response(self, name: str, provider: str, title: str, text: str) -> None:
        """スロットの応答が終わったことを通知欄に出す。非公開のスロットの分は出さない。"""
        with self._lock:
            is_private = self._roster.is_private(runtime_slot_key(name, provider))
        if not is_private:
            self.add_notification(f"{name} {title}", text, source="ARGOS")

    def set_conversation_memory_enabled(self, enabled: bool) -> None:
        """会話引き継ぎ操作の利用可否を表示状態へ設定する。"""
        with self._lock:
            self._capabilities["conversation_memory"] = bool(enabled)
            self._publish_locked()

    def set_slot_busy(self, name: str, provider: str, busy: bool) -> None:
        """スロットの処理中状態を更新する。"""
        with self._lock:
            self._roster.set_busy(self._ensure_slot_locked(name, provider), busy)
            self._publish_locked()

    def is_slot_busy(self, name: str, provider: str) -> bool:
        """スロットが応答を作っている途中かを返す。"""
        with self._lock:
            return self._roster.is_busy(runtime_slot_key(name, provider))

    def has_unread_slot(self, name: str) -> bool:
        """指定した名前のスロットに、未読の応答があるか返す。"""
        with self._lock:
            return self._roster.has_unread(name)

    def set_slot_unread(self, name: str, provider: str, unread: bool) -> None:
        """スロットの未読応答状態を更新する。"""
        with self._lock:
            self._roster.set_unread(self._ensure_slot_locked(name, provider), unread)
            self._publish_locked()

    def set_audio_muted(self, muted: bool) -> None:
        """音声読み上げのミュート状態を更新する。"""
        with self._lock:
            self._audio = {**self._audio, "muted": muted, "updated_at": now_iso()}
            self._publish_locked()

    def is_audio_muted(self) -> bool:
        """音声読み上げがミュート中かを返す。"""
        with self._lock:
            return bool(self._audio["muted"])

    def set_audio_volume(self, volume: int) -> None:
        """音声読み上げの音量表示を更新する。"""
        with self._lock:
            self._audio = {**self._audio, "volume": max(0, min(100, int(volume))), "updated_at": now_iso()}
            self._publish_locked()

    def set_microphone_enabled(self, enabled: bool) -> None:
        """マイク入力の受付状態を更新する。"""
        with self._lock:
            self._microphone = {"enabled": bool(enabled), "updated_at": now_iso()}
            self._publish_locked()

    def set_wifi_status(self, status: Mapping[str, object]) -> None:
        """Wi-Fi接続状態を更新する。"""
        with self._lock:
            self._network = {**self._network, "wifi": wifi_from_status(status, now_iso())}
            self._publish_locked()

    def set_bluetooth_devices(self, devices: list[str]) -> None:
        """接続中のBluetooth機器種別が変わったときだけ画面へ通知する。"""
        allowed = {"keyboard", "mouse", "headphones", "speaker", "bluetooth"}
        normalized = list(dict.fromkeys(kind for kind in devices if kind in allowed))
        with self._lock:
            if normalized == self._bluetooth_devices:
                return
            self._bluetooth_devices = normalized
            self._publish_locked()

    def set_agent_usage(self, provider: str, usage: JsonObject) -> None:
        """エージェントプロバイダ別の利用枠表示を更新する。"""
        with self._lock:
            normalized = provider.strip().lower()
            self._agent_usage[normalized] = {**deepcopy(usage), "provider": normalized}
            self._publish_locked()

    def has_agent_usage(self, provider: str) -> bool:
        """指定プロバイダの利用枠表示が既にあるか返す。"""
        with self._lock:
            return provider.strip().lower() in self._agent_usage

    def wake_display(self) -> None:
        """音声再生などの利用者向け出力に合わせて画面を起こす。"""
        with self._lock:
            self._display_activity = {
                "sequence": self._display_activity["sequence"] + 1,
                "updated_at": now_iso(),
            }
            self._publish_locked()

    def add_message(self, role: str, text: str, streaming: bool = False) -> str:
        """会話メッセージを追加し、メッセージIDを返す。"""
        with self._lock:
            message_id = self._conversations.add(self._conversations.current_key, role, text, streaming=streaming)
            self._publish_locked()
        return message_id

    def add_message_to_slot(
        self,
        name: str,
        provider: str,
        role: str,
        text: str,
        streaming: bool = False,
    ) -> str:
        """指定スロットへ会話メッセージを追加し、メッセージIDを返す。"""
        with self._lock:
            self._ensure_slot_locked(name, provider)
            message_id = self._conversations.add(runtime_slot_key(name, provider), role, text, streaming=streaming)
            self._publish_locked()
        return message_id

    def slot_messages(self, name: str, provider: str) -> list[Message]:
        """指定スロットの会話履歴を返す。"""
        with self._lock:
            return self._conversations.messages(runtime_slot_key(name, provider))

    def replace_slot_messages(self, name: str, provider: str, messages: Sequence[Mapping[str, object]]) -> None:
        """指定スロットの会話履歴を外部履歴で置き換える。"""
        with self._lock:
            self._ensure_slot_locked(name, provider)
            self._conversations.replace(runtime_slot_key(name, provider), messages)
            self._publish_locked()

    def merge_slot_messages(self, name: str, provider: str, messages: Sequence[Mapping[str, object]]) -> None:
        """保存済み履歴を残し、外部履歴の未登録メッセージだけを追加する。"""
        existing = self.slot_messages(name, provider)
        seen = {message_identity(item) for item in existing}
        merged: list[Mapping[str, object]] = list(existing)
        for item in messages:
            identity = message_identity(item)
            if identity not in seen:
                merged.append(item)
                seen.add(identity)
        self.replace_slot_messages(name, provider, merged)

    def export_histories(self) -> dict[str, list[Mapping[str, object]]]:
        """永続化用に全スロットの会話履歴を返す。"""
        with self._lock:
            return self._conversations.export()

    def restore_histories(self, histories: StoredHistories) -> None:
        """保存済みの履歴を、set_slots で設定したスロットの分だけ表示状態へ復元する。

        設定に無いスロットの履歴は画面に出さずに保持し、そのスロットを設定へ戻したときに使えるよう保存し続ける。
        """
        for key, messages in histories.items():
            if "\0" not in key:
                continue
            provider, name = key.split("\0", 1)
            if not (name and provider):
                continue
            with self._lock:
                is_configured = self._roster.contains(key)
                if not is_configured:
                    self._conversations.hide(key, messages)
            if is_configured:
                self.replace_slot_messages(name, provider, messages)

    def append_message(self, message_id: str, delta: str) -> None:
        """指定メッセージへ応答差分を追記する。"""
        if not delta:
            return
        with self._lock:
            message = self._conversations.find(message_id)
            if message is None:
                return
            message["text"] += delta
            self._publish_locked()

    def finish_message(self, message_id: str) -> None:
        """指定メッセージのストリーミング完了を記録する。"""
        with self._lock:
            message = self._conversations.find(message_id)
            if message is None:
                return
            message["streaming"] = False
            self._publish_locked()

    def reconcile_runner_result(self, name: str, provider: str, result: str) -> bool:
        """切断前まで表示した端末応答をRunnerの完成結果で補完する。"""
        with self._lock:
            message = self._conversations.last_assistant_message(runtime_slot_key(name, provider))
            if message is None or not result.startswith(str(message.get("text", ""))):
                return False
            message["text"] = result
            message["streaming"] = False
            self._publish_locked()
            return True

    def add_notification(
        self,
        title: str,
        text: str,
        source: str = "",
        look: NotificationLook | None = None,
        speech: NotificationSpeech | None = None,
    ) -> str:
        """外部通知を追加し、通知IDを返す。

        look.display が ``center`` の場合は、右パネルの通知履歴に加えて画面中央の
        大きなアラート表示（center_alert）も更新する。
        """
        with self._lock:
            announced = self._board.add(title, text, source, look or NotificationLook(), speech or NotificationSpeech())
            self._publish_locked()
        self._notify_listeners(announced)
        return announced["id"]

    def add_notification_listener(self, listener: Callable[[Notification], object]) -> None:
        """通知が追加されたときに呼ばれる関数を登録する。"""
        with self._lock:
            self._notification_listeners.append(listener)

    def _notify_listeners(self, notice: Notification) -> None:
        """登録済みの関数へ、追加された通知を渡す。関数の例外で通知の追加は失敗させない。"""
        with self._lock:
            listeners = list(self._notification_listeners)
        for listener in listeners:
            try:
                listener(notice.copy())
            except Exception:  # noqa: BLE001 - 読み上げなどの失敗で、通知の追加を失敗させない
                log.exception("通知の追加を受け取る処理に失敗しました")

    def clear_center_alert(self) -> None:
        """画面中央の大きなアラート表示を消去する。"""
        with self._lock:
            self._board.clear_center_alert()
            self._publish_locked()

    def add_error_notification(self, source: str, text: str) -> str:
        """内部エラーを通知し、直前と同じ内容なら重複追加しない。"""
        with self._lock:
            latest = self._board.latest_error(source, text)
            if latest is not None:
                return latest["id"]
            announced = self._board.add_error(source, text)
            self._publish_locked()
        self._notify_listeners(announced)
        return announced["id"]

    def clear_notifications(self) -> None:
        """外部通知をすべて削除する。"""
        with self._lock:
            self._board.clear()
            self._publish_locked()

    def subscribe(self) -> queue.Queue[int]:
        """SSE通知用キューを登録する。"""
        with self._lock:
            return self._changes.subscribe()

    def unsubscribe(self, subscriber: queue.Queue[int]) -> None:
        """SSE通知用キューを解除する。"""
        with self._lock:
            self._changes.unsubscribe(subscriber)

    def push_overlay(self, target_slot: str, overlay: OverlayContent, replace_top: bool = False) -> None:
        """指定したスロットにオーバーレイを表示する。"""
        with self._lock:
            self._overlays.push(target_slot, overlay, replace_top=replace_top)
            self._publish_locked()

    def pop_overlay(self, target_slot: str, all_layers: bool = False) -> None:
        """指定したスロット（またはすべて）から一時コンテンツを消去（スタックからPop）。

        all_layers=True なら、重なっている一時コンテンツをすべて消し、既定の表示へ戻す。
        """
        with self._lock:
            self._overlays.pop(target_slot, all_layers=all_layers)
            self._publish_locked()

    def swap_slots(self) -> None:
        """左右のスロットの表示内容を入れ替える（スタック全体を交換）。"""
        with self._lock:
            self._overlays.swap()
            self._publish_locked()

    def _ensure_slot_locked(self, name: str, provider: str) -> str:
        """スロット表示情報を必要に応じて作成し、そのキーを返す。"""
        return self._roster.ensure(name, provider, current_key=self._conversations.current_key)

    def _publish_locked(self) -> None:
        """状態更新を購読者へ通知する。"""
        self._changes.publish()
