"""ダッシュボードのサーバーの設定と、要求を受けたときに呼ぶ ARGOS 本体の口。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from argos.services.dashboard.location import DEFAULT_GPS_DEVICE_PATH
from argos.services.dashboard.terminal_gateway import TerminalGateway

DEFAULT_CAMERA_SNAPSHOT_PATH = Path("/tmp/argos/camera-latest.jpg")
DEFAULT_UPLOAD_DIR = Path("/tmp/argos/uploads")
DEFAULT_UPLOAD_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_UPLOAD_KEEP = 50
DEFAULT_SCREENSAVER_SECONDS = 300.0
DEFAULT_SP_NOTICE_SECONDS = 8.0
DEFAULT_REMOTE_LOCATION_TIMEOUT_SECONDS = 2.0
FONT_SIZE_OPTIONS = frozenset({"small", "medium", "large", "xlarge"})
DEFAULT_FONT_SIZE = "medium"
DEFAULT_LAYOUT = "standard"

# 画面の操作（/api/control）と外部表示イベント（/api/events）を ARGOS 本体へ渡す口
ControlHandler = Callable[[Mapping[str, object]], Mapping[str, object]]
EventHandler = Callable[[Mapping[str, object], Mapping[str, object]], None]


@dataclass(frozen=True)
class DashboardTlsConfig:
    """ダッシュボードのHTTPS設定。"""

    is_enabled: bool = False
    certificate_path: Path = Path("~/.config/argos/tls/dashboard.crt")
    key_path: Path = Path("~/.config/argos/tls/dashboard.key")

    def expanded(self) -> DashboardTlsConfig:
        """証明書と鍵のパスの `~` を展開した設定を返す。"""
        return replace(self, certificate_path=self.certificate_path.expanduser(), key_path=self.key_path.expanduser())


@dataclass(frozen=True)
class DashboardView:
    """画面の表示の設定（閲覧キー・スクリーンセーバー・文字の大きさ・レイアウト・待機画面）。"""

    view_key: str = ""
    screensaver_seconds: float = DEFAULT_SCREENSAVER_SECONDS
    sp_notice_seconds: float = DEFAULT_SP_NOTICE_SECONDS
    default_font_size: str = DEFAULT_FONT_SIZE
    default_layout: str = DEFAULT_LAYOUT
    idle_url: str = ""

    def normalized(self) -> DashboardView:
        """文字の大きさとレイアウトを、画面が知っている値にそろえた設定を返す。"""
        return replace(
            self,
            default_font_size=normalize_font_size(self.default_font_size),
            default_layout=normalize_layout(self.default_layout),
        )


@dataclass(frozen=True)
class LocationSource:
    """地図に出す現在地の取り方。provider が remote なら URL から、local なら GPS 機器から読む。"""

    provider: str = "local"
    gps_device_path: Path = DEFAULT_GPS_DEVICE_PATH
    remote_url: str = ""
    remote_timeout_seconds: float = DEFAULT_REMOTE_LOCATION_TIMEOUT_SECONDS
    remote_token: str = ""


@dataclass(frozen=True)
class UploadStore:
    """通知の画像のアップロード先と、受け取る大きさ・残す枚数。"""

    directory: Path = DEFAULT_UPLOAD_DIR
    max_bytes: int = DEFAULT_UPLOAD_MAX_BYTES
    keep: int = DEFAULT_UPLOAD_KEEP


@dataclass(frozen=True)
class DashboardServerConfig:
    """ダッシュボードのサーバーの設定。token は更新系 API の Bearer トークン。"""

    host: str
    port: int
    token: str
    view: DashboardView = field(default_factory=DashboardView)
    location: LocationSource = field(default_factory=LocationSource)
    uploads: UploadStore = field(default_factory=UploadStore)
    camera_snapshot_path: Path = DEFAULT_CAMERA_SNAPSHOT_PATH
    config_path: Path = Path("config.yaml")
    tls: DashboardTlsConfig = field(default_factory=DashboardTlsConfig)


@dataclass(frozen=True)
class DashboardHandlers:
    """要求を受けたときに呼ぶ ARGOS 本体の口。None の口に当たる API は 503 を返す。"""

    control: ControlHandler | None = None
    event: EventHandler | None = None
    terminal: TerminalGateway | None = None


def normalize_font_size(value: str) -> str:
    """ダッシュボードのフォントサイズ設定を正規化する。"""
    normalized = str(value or "").strip().lower()
    return normalized if normalized in FONT_SIZE_OPTIONS else DEFAULT_FONT_SIZE


def normalize_layout(value: str) -> str:
    """ダッシュボードのレイアウト設定を正規化する。"""
    normalized = str(value or "").strip().lower()
    if normalized in ("grid", "tiles", "tile"):
        return "grid"
    return "sp" if normalized in ("sp", "mobile") else DEFAULT_LAYOUT
