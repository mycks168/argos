"""labwc上のAndroidとARGOSの画面配置を操作する。"""

import argparse
import fcntl
import json
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TypedDict

from argos.tools.window_layout.dashboard_layout import (
    apply_dashboard_layout,
    desired_dashboard_layout,
    ensure_conversation_right,
)
from argos.tools.window_layout.desktop import (
    ARGOS_MATCH,
    UnsupportedDesktopError,
    effective_panel_height,
    hide_panel,
    panel_running,
    preflight,
    resolve_display,
    show_panel,
)
from argos.tools.window_layout.geometry import (
    Rect,
    Size,
    center_pane,
    parse_pane,
    plan_android,
)
from argos.tools.window_layout.labwc_binding import (
    LAYOUT_KEY,
    Arrangement,
    Screen,
    build_binding,
)
from argos.tools.window_layout.layout_settings import (
    ANDROID_APPS,
    LayoutState,
    configured_package,
    default_mode,
    load_state,
)
from argos.tools.window_layout.waydroid import (
    android_id,
    android_size,
    ensure_android,
    restart_android,
    wait_window,
    window_exists,
)

LOCK_WAIT_SECONDS = 300


# 起動直後はダッシュボードが立ち上がるまで接続待ち画面のままなので、長めに待つ。
BOOT_WAIT_SECONDS = 300


# ダッシュボードのレイアウトを変えるとキオスクが再起動するので、新しい窓が出るまで待つ秒数。
KIOSK_RESTART_WAIT_SECONDS = 120


# labwcの設定の読み直しと、キー入力の反映を待つ間。
LABWC_SETTLE_SECONDS = 0.5


# パネルを止めてから、窓が上端まで使えるようになるまでの間と、再開したパネルが場所を取るまでの間。
PANEL_HIDE_SETTLE_SECONDS = 0.5


PANEL_SHOW_SETTLE_SECONDS = 1


COMMAND_TIMEOUT_SECONDS = 5


PRESS_LAYOUT_KEY = ["wtype", "-M", "logo", "-M", "ctrl", "-M", "alt", "-k", "F12", "-m", "alt", "-m", "ctrl", "-m", "logo"]


@dataclass(frozen=True)
class Desktop:
    """配置に使うデスクトップ。labwcへ渡す環境変数と、画面の大きさ・パネルの高さ。"""

    env: dict[str, str]
    width: int
    height: int
    panel_height: int


@dataclass(frozen=True)
class AndroidPlan:
    """Androidの窓の矩形と、その矩形に必要な描画サイズ・今の描画サイズ。"""

    rect: Rect | None
    needed: Size | None
    current: Size | None
    restart_required: bool


class LayoutReport(TypedDict, total=False):
    """配置の結果として標準出力へ書くJSON。保存する状態に、画面とAndroidの情報を足す。"""

    ratio: int
    side: str
    mode: str
    pane: Rect | None
    panel_hidden: bool
    return_mode: str | None
    skipped: str
    display: Size
    dashboard_layout: str | None
    dashboard_restarted: bool
    conversation: str
    android_rect: Rect | None
    android_needed: Size | None
    android_current: Size | None
    restart_required: bool
    pane_rect: Rect
    android_fit: bool


def acquire_lock(lock: IO[str], wait: int | None = None) -> None:
    """配置操作の排他ロックを取る。他の操作が終わるまで最大wait秒待つ。

    キオスクの再起動で配置サービス(boot)も動くため、失敗にせず順番を待つ。
    """
    for _ in range(LOCK_WAIT_SECONDS if wait is None else wait):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(1)
    raise RuntimeError("別の画面配置の操作が続いているため、実行できません")


def main() -> None:
    """保存済みの配置設定を使って、ARGOSとAndroidの画面配置を切り替える。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["split", "android", "argos", "pane", "show", "hide", "restore", "swap", "boot", "status"])
    parser.add_argument("--ratio", type=int)
    parser.add_argument("--side", choices=["left", "right"])
    parser.add_argument("--pane", help="paneモードでAndroidを重ねる範囲 x,y,w,h。autoで画面幅から自動計算")
    parser.add_argument("--width", type=int, help="画面の幅。省略すると出力から自動取得する")
    parser.add_argument("--height", type=int, help="画面の高さ。省略すると出力から自動取得する")
    parser.add_argument("--restart-android", action="store_true", help="Androidの描画サイズが合わないとき、サイズを変えてWaydroidを再起動する（ナビが中断される）")
    args = parser.parse_args()
    path = Path.home()/".local/state/argos/window-layout.json"
    if args.mode == "status":
        print(json.dumps(load_state(path), ensure_ascii=False))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("w") as lock:
        acquire_lock(lock)
        # ロック取得後に読み直し、同時操作による状態の取り違えを防ぐ。
        apply_layout(args, load_state(path), path)


def update_state(args: argparse.Namespace, state: LayoutState) -> None:
    """コマンドに合わせて、モード・比率・左右・戻し先を更新する。"""
    previous = state["mode"]
    if args.mode == "show":
        # 隠す前の配置へ戻す。隠していなければ今の配置を再適用する。
        state["mode"] = (state["return_mode"] or default_mode()) if previous == "argos" else previous
    elif args.mode == "hide":
        state["mode"] = "argos"
    elif args.mode == "restore":
        state["mode"] = default_mode()
    elif args.mode == "swap":
        state["mode"] = "split"
    elif args.mode != "boot":
        state["mode"] = args.mode
    if state["mode"] == "argos" and previous != "argos":
        state["return_mode"] = previous
    if args.ratio is not None:
        state["ratio"] = args.ratio
    if args.side:
        state["side"] = args.side
    if args.mode == "swap":
        state["side"] = "right" if state["side"] == "left" else "left"


def apply_layout(args: argparse.Namespace, state: LayoutState, path: Path) -> None:
    """一時的なキー割り当てで配置し、終了時に元の設定を復元する。

    bootは保存済みの状態をそのまま再適用する。Androidアプリが未設定、または
    labwcのセッションでない端末では何もしないため、Waydroidを使わない端末の
    起動サービスに入れても失敗しない。
    """
    update_state(args, state)
    package = configured_package()
    desktop = _prepare_desktop(args, state, package)
    if desktop is None:
        return
    android = _plan_android_window(args, state, desktop)
    # Androidの復旧はARGOSの起動を待たずに先に行う。ARGOSのダッシュボードは起動が遅いことがある。
    if package and state["mode"] != "argos":
        ensure_android(package)
    restarted = _apply_dashboard(args, state)
    _place_panel(state)
    top = desktop.panel_height if state["mode"] in ("split", "android") else 0
    pane_state = state.copy()
    pane_state["pane"] = android.rect
    arrangement = Arrangement(pane_state, package, Screen(desktop.width, desktop.height, top), _fullscreen_targets(package))
    _press_layout_key(desktop.env, arrangement)
    _save_state(state, path)
    print(json.dumps(_report(state, desktop, android, restarted), ensure_ascii=False))


def _prepare_desktop(args: argparse.Namespace, state: LayoutState, package: str | None) -> Desktop | None:
    """配置できる端末か確かめ、画面の大きさを決める。bootで配置できない端末なら理由を出してNoneを返す。"""
    if state["mode"] != "argos" and not package:
        if args.mode == "boot":
            _print_skipped(state, "Androidアプリ未設定")
            return None
        raise RuntimeError(f"Androidアプリが未設定です。config.yamlのwindow_layout.android_appに{'/'.join(ANDROID_APPS)}を指定してください")
    try:
        env = preflight()
    except UnsupportedDesktopError as exc:
        if args.mode != "boot":
            raise
        _print_skipped(state, str(exc))
        return None
    width, height = resolve_display(args)
    if args.pane is not None:
        state["pane"] = parse_pane(args.pane, width, height)
    return Desktop(env, width, height, effective_panel_height())


def _print_skipped(state: LayoutState, reason: str) -> None:
    """配置しなかった理由を、今の状態と一緒に出す。"""
    report = _state_report(state)
    report["skipped"] = reason
    print(json.dumps(report, ensure_ascii=False))


def _plan_android_window(args: argparse.Namespace, state: LayoutState, desktop: Desktop) -> AndroidPlan:
    """Androidの窓の矩形を決める。描画サイズが合わず、再起動を許されていればサイズを変えて再起動する。"""
    size = android_size() if state["mode"] != "argos" else None
    rect, needed = plan_android(state, desktop.width, desktop.height, desktop.panel_height, size)
    restart_required = needed is not None and size is not None and needed != size
    if needed is not None and restart_required and args.restart_android:
        restart_android(needed)
        size, restart_required = needed, False
        rect, needed = plan_android(state, desktop.width, desktop.height, desktop.panel_height, size)
    return AndroidPlan(rect, needed, size, restart_required)


def _apply_dashboard(args: argparse.Namespace, state: LayoutState) -> bool:
    """ダッシュボードのレイアウトを合わせ、ARGOSの窓が出るまで待つ。キオスクを再起動したらTrue。"""
    restarted = apply_dashboard_layout(state["mode"])
    if restarted and not wait_window(ARGOS_MATCH, KIOSK_RESTART_WAIT_SECONDS):
        raise RuntimeError("ダッシュボードのレイアウト切り替え後に、ARGOSのウィンドウが現れませんでした")
    if args.mode == "boot" and not wait_window(ARGOS_MATCH, BOOT_WAIT_SECONDS):
        raise RuntimeError("ARGOSのウィンドウが現れませんでした")
    return restarted


def _place_panel(state: LayoutState) -> None:
    """重ねる表示ではパネルを止め、通常の配置に戻すときは、このツールが止めたパネルを再開する。"""
    if state["mode"] == "pane":
        # 上部を占有するパネルがあると窓を最上端に置けないため、先に止める。
        if shutil.which("wf-panel-pi") and (state["panel_hidden"] or panel_running()):
            hide_panel()
            state["panel_hidden"] = True
            time.sleep(PANEL_HIDE_SETTLE_SECONDS)
        return
    if not state["panel_hidden"]:
        return
    if not panel_running():
        show_panel()
        time.sleep(PANEL_SHOW_SETTLE_SECONDS)
    state["panel_hidden"] = False


def _fullscreen_targets(package: str | None) -> tuple[str, ...]:
    """いま全画面になっている窓（"android"・"argos"）を返す。窓が見つからなければエラー。"""
    targets = [("argos", ARGOS_MATCH)]
    if package and window_exists("app_id:" + android_id(package)):
        targets.insert(0, ("android", "app_id:" + android_id(package)))
    fullscreen = []
    for target, match in targets:
        subprocess.run(["wlrctl", "toplevel", "find", match], check=True, timeout=COMMAND_TIMEOUT_SECONDS)
        if window_exists(match, "state:fullscreen"):
            fullscreen.append(target)
    return tuple(fullscreen)


def _press_layout_key(env: dict[str, str], arrangement: Arrangement) -> None:
    """専用キーに配置を割り当てて押し、終わったら元のrc.xmlへ戻す。"""
    config = Path.home()/".config/labwc/rc.xml"
    original = config.read_bytes()
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    root = ET.fromstring(original, parser=parser)
    if any(node.get("key") == LAYOUT_KEY for node in root.iter()):
        raise RuntimeError(f"専用キー{LAYOUT_KEY}が既に使われています")
    root = build_binding(root, arrangement)
    backup = config.with_suffix(".xml.before-argos-layout")
    if not backup.exists():
        shutil.copy2(config, backup)
    temp = config.with_suffix(".xml.tmp")
    try:
        ET.ElementTree(root).write(temp, encoding="utf-8", xml_declaration=True)
        temp.replace(config)
        subprocess.run(["labwc", "-r"], check=True, env=env, timeout=COMMAND_TIMEOUT_SECONDS)
        time.sleep(LABWC_SETTLE_SECONDS)
        subprocess.run(PRESS_LAYOUT_KEY, check=True, timeout=COMMAND_TIMEOUT_SECONDS)
        time.sleep(LABWC_SETTLE_SECONDS)
    finally:
        temp.write_bytes(original)
        temp.replace(config)
        subprocess.run(["labwc", "-r"], check=True, env=env, timeout=COMMAND_TIMEOUT_SECONDS)


def _save_state(state: LayoutState, path: Path) -> None:
    """配置の状態を、書きかけのファイルが残らないよう置き換えで保存する。"""
    saved = path.with_suffix(".tmp")
    saved.write_text(json.dumps(state))
    saved.replace(path)


def _state_report(state: LayoutState) -> LayoutReport:
    """保存する状態を、報告の形へ写す。"""
    return LayoutReport(
        ratio=state["ratio"],
        side=state["side"],
        mode=state["mode"],
        pane=state["pane"],
        panel_hidden=state["panel_hidden"],
        return_mode=state["return_mode"],
    )


def _report(state: LayoutState, desktop: Desktop, android: AndroidPlan, restarted: bool) -> LayoutReport:
    """配置の結果をまとめる。Androidを使う配置では、窓の矩形と描画サイズが合っているかも入れる。"""
    report = _state_report(state)
    report["display"] = [desktop.width, desktop.height]
    report["dashboard_layout"] = desired_dashboard_layout(state["mode"])
    report["dashboard_restarted"] = restarted
    if state["mode"] == "pane":
        report["conversation"] = ensure_conversation_right()
    if state["mode"] != "argos":
        report["android_rect"] = android.rect
        report["android_needed"] = android.needed
        report["android_current"] = android.current
        report["restart_required"] = android.restart_required
        if state["mode"] == "pane":
            report["pane_rect"] = state["pane"] or center_pane(desktop.width, desktop.height)
        # Waydroidの窓はAndroidの描画サイズより小さくできないため、サイズが違うとはみ出す。
        report["android_fit"] = not android.restart_required
    return report
