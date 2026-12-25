"""ダッシュボードの表示状態の形。

画面へはこの形のまま JSON で送るため、TypedDict で書き、キーの名前と有無を変えない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NotRequired, TypedDict

from argos.value_types.json_types import JsonObject


class Message(TypedDict):
    """会話の1件。"""

    id: str
    role: str
    text: str
    streaming: bool
    created_at: str


class SlotInfo(TypedDict):
    """エージェントスロットの表示情報。"""

    key: str
    name: str
    provider: str
    model: str
    active: bool
    busy: bool
    unread: bool
    updated_at: str


class StatusInfo(TypedDict):
    """ARGOS の動作状態。"""

    code: str
    label: str
    updated_at: str


class AgentInfo(TypedDict):
    """現在のエージェントスロット。"""

    name: str
    provider: str
    usage_provider: str
    updated_at: str
    model: NotRequired[str]


class AudioInfo(TypedDict):
    """読み上げのミュートと音量。"""

    muted: bool
    volume: int
    updated_at: str


class MicrophoneInfo(TypedDict):
    """マイク入力の受付状態。"""

    enabled: bool
    updated_at: str


class WifiInfo(TypedDict):
    """Wi-Fi の接続状態。"""

    connected: bool
    interface: str
    ssid: str
    quality: int | None
    level_dbm: int | None
    updated_at: str


class NetworkInfo(TypedDict):
    """ネットワークの状態。"""

    wifi: WifiInfo


class Notification(TypedDict):
    """通知欄の1件。"""

    id: str
    title: str
    text: str
    source: str
    priority: str
    image_url: str
    link_url: str
    display: str
    duration_seconds: float
    created_at: str
    speech_title: NotRequired[str]
    speech_text: NotRequired[str]
    sender_speaks: NotRequired[bool]


class CenterAlert(TypedDict):
    """画面中央の大きなアラート。表示中は通知の中身を持つ。"""

    active: bool
    updated_at: str
    id: NotRequired[str]
    title: NotRequired[str]
    text: NotRequired[str]
    source: NotRequired[str]
    priority: NotRequired[str]
    image_url: NotRequired[str]
    link_url: NotRequired[str]
    display: NotRequired[str]
    duration_seconds: NotRequired[float]
    created_at: NotRequired[str]
    speech_title: NotRequired[str]
    speech_text: NotRequired[str]
    sender_speaks: NotRequired[bool]


class OverlayItem(TypedDict):
    """左右の表示枠に重ねる1枚。既定の枠（会話・通知）は中身を持たない。"""

    type: str
    title: str
    created_at: str
    content: NotRequired[str]
    url: NotRequired[str]
    options: NotRequired[JsonObject]


class OverlayState(TypedDict):
    """いちばん上に重ねている表示。重ねていなければ active だけを持つ。"""

    active: bool
    updated_at: str
    type: NotRequired[str]
    title: NotRequired[str]
    content: NotRequired[str]
    url: NotRequired[str]
    options: NotRequired[JsonObject]


class DisplayActivity(TypedDict):
    """画面を起こした回数。増えたら画面がスクリーンセーバーを解く。"""

    sequence: int
    updated_at: str


class Capabilities(TypedDict):
    """画面で使える操作。"""

    conversation_memory: bool


class AgentUsageView(TypedDict):
    """利用枠の表示。current は現在のプロバイダの分。"""

    current: JsonObject | None
    providers: dict[str, JsonObject]


class SlotStacks(TypedDict):
    """左右の表示枠の重なり。"""

    center: list[OverlayItem]
    right: list[OverlayItem]


class Snapshot(TypedDict):
    """画面へ送る表示状態の全体。"""

    revision: int
    status: StatusInfo
    agent: AgentInfo
    slots: list[SlotInfo]
    agent_usage: AgentUsageView
    audio: AudioInfo
    microphone: MicrophoneInfo
    network: NetworkInfo
    bluetooth_devices: list[str]
    center_alert: CenterAlert
    overlay: OverlayState
    display_activity: DisplayActivity
    capabilities: Capabilities
    messages: list[Message]
    notifications: list[Notification]
    slot_stacks: SlotStacks


@dataclass(frozen=True)
class NotificationLook:
    """通知の見せ方。display が center なら画面中央にも出し、duration_seconds 後に消す（0以下なら残す）。"""

    priority: str = "normal"
    image_url: str = ""
    link_url: str = ""
    display: str = "toast"
    duration_seconds: float = 0.0


@dataclass(frozen=True)
class NotificationSpeech:
    """通知の読み上げ方。題名と本文が空なら通知の題名と本文を読む。

    sender_speaks は、送り手が読み上げるかどうかを指定した通知。その場合は外部通知の処理が
    読み上げを決めるので、通知の読み上げ（NoticeSpeaker）は読まない（同じ通知を2回読まないため）。
    """

    title: str = ""
    text: str = ""
    sender_speaks: bool = False


@dataclass(frozen=True)
class OverlayContent:
    """重ねて表示する1枚の中身（種類・題名・本文・URL・種類ごとの設定）。"""

    type: str
    title: str
    content: str = ""
    url: str = ""
    options: JsonObject | None = None
