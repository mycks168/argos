"""画面配置の設定（config.yaml の window_layout）の読み取りと、保存する配置の状態。"""

import json
from pathlib import Path
from typing import Literal, TypedDict

from argos.tools.window_layout.geometry import (
    DEFAULT_RATIO_PERCENT,
    MAX_RATIO_PERCENT,
    MIN_RATIO_PERCENT,
    Rect,
)
from argos.yaml_config import project_environment

# split=左右に並べる、android=Androidだけ、argos=ARGOSだけ、pane=ダッシュボードの中央へAndroidを重ねる。
LayoutMode = Literal["split", "android", "argos", "pane"]
Side = Literal["left", "right"]

# 実機で動作を確認したアプリだけを登録する。増やすときはウィンドウの出現・全画面・分割を確認してから足す。
ANDROID_APPS: dict[str, str] = {"maps": "com.google.android.apps.maps"}


APP_SETTING = "ARGOS_WINDOW_LAYOUT_ANDROID_APP"


STYLE_SETTING = "ARGOS_WINDOW_LAYOUT_STYLE"


RATIO_SETTING = "ARGOS_WINDOW_LAYOUT_SPLIT_RATIO"


PANEL_HEIGHT_SETTING = "ARGOS_WINDOW_LAYOUT_PANEL_HEIGHT"


RESTART_SERVICES_SETTING = "ARGOS_WINDOW_LAYOUT_RESTART_SERVICES"


DASHBOARD_LAYOUT_SETTING = "ARGOS_WINDOW_LAYOUT_DASHBOARD_LAYOUT"


DASHBOARD_LAYOUTS = ("standard", "sp", "grid")


SWAP_SETTING = "ARGOS_WINDOW_LAYOUT_SWAP_CONVERSATION"


VIEW_SETTING = "ARGOS_WINDOW_LAYOUT_ANDROID_VIEW"


# Androidの見せ方。app=アプリごとに別のウィンドウ、full=Android全体を1つのウィンドウにして、中でアプリを切り替える。
ANDROID_VIEWS = ("app", "full")


# 表示方式の名前と、対応するモード。overlayはダッシュボードの中央ペインへ重ねる。
STYLE_MODES: dict[str, LayoutMode] = {"overlay": "pane", "split": "split"}


class LayoutState(TypedDict):
    """保存する画面配置の状態。paneは重ねる範囲（Noneなら画面幅から自動計算）、return_modeは隠す前のモード。"""

    ratio: int
    side: Side
    mode: LayoutMode
    pane: Rect | None
    panel_hidden: bool
    return_mode: LayoutMode | None


def load_state(path: Path) -> LayoutState:
    """保存済みの配置を読み、未保存の項目は設定に基づく既定値で補う。保存ファイルにある余分な項目は捨てる。"""
    saved = json.loads(path.read_text()) if path.exists() else {}
    mode = default_mode()
    ratio = configured_int(RATIO_SETTING, DEFAULT_RATIO_PERCENT, MIN_RATIO_PERCENT, MAX_RATIO_PERCENT)
    return LayoutState(
        ratio=saved.get("ratio", ratio),
        side=saved.get("side", "left"),
        mode=saved.get("mode", mode),
        pane=saved.get("pane"),
        panel_hidden=saved.get("panel_hidden", False),
        return_mode=saved.get("return_mode"),
    )


def setting(name: str) -> str:
    """設定値を返す。空でない環境変数を優先し、なければconfig.yamlを読む。

    古い.envの空欄がconfig.yamlの設定を打ち消さないよう、空の環境変数は無視する。
    """
    return project_environment().get(name, "").strip()


def configured_package() -> str | None:
    """設定されたAndroidアプリのパッケージ名を返す。未設定ならNone。登録のない名前は拒否する。"""
    name = setting(APP_SETTING)
    if not name:
        return None
    if name not in ANDROID_APPS:
        raise RuntimeError(f"未対応のAndroidアプリ設定です: {name}（対応: {', '.join(ANDROID_APPS)}）")
    return ANDROID_APPS[name]


def configured_int(name: str, default: int, minimum: int, maximum: int) -> int:
    """整数の設定値を返す。未設定なら既定値。範囲外や数値でなければエラー。"""
    raw = setting(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name}は整数で指定してください: {raw}") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name}は{minimum}〜{maximum}で指定してください: {raw}")
    return value


def default_mode() -> LayoutMode:
    """設定の表示方式(overlay/split)に対応する、最初に使うモードを返す。未設定はsplit。"""
    style = setting(STYLE_SETTING) or "split"
    if style not in STYLE_MODES:
        raise RuntimeError(f"表示方式はoverlayまたはsplitで指定してください: {style}")
    return STYLE_MODES[style]
