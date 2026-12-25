"""labwc のデスクトップの確認・画面の大きさの取得と、上部のパネル（wf-panel-pi）の表示と非表示。"""

import argparse
import json
import os
import shutil
import subprocess

from argos.tools.window_layout.layout_settings import (
    PANEL_HEIGHT_SETTING,
    configured_int,
)

ARGOS_MATCH = "title:ARGOS Dashboard"


DEFAULT_PANEL_HEIGHT = 36


MAX_PANEL_HEIGHT = 200


PANEL_BINARY = "/usr/bin/wf-panel-pi"


def panel_running() -> bool:
    """Raspberry Pi OSのパネル(wf-panel-pi)が動いているか確認する。"""
    result = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "wf-panel-pi"], capture_output=True, check=False, timeout=5)
    return result.returncode == 0


def hide_panel() -> None:
    """パネルを止める。パネルが確保する上部の領域があると、窓を画面の最上端に置けない。

    lwrespawnが再起動してしまうため、先に見張り役を止める。
    """
    uid = str(os.getuid())
    subprocess.run(["pkill", "-u", uid, "-f", f"^/bin/sh .*lwrespawn {PANEL_BINARY}$"], check=False, timeout=5)
    subprocess.run(["pkill", "-u", uid, "-x", "wf-panel-pi"], check=False, timeout=5)


def show_panel() -> None:
    """止めたパネルを、元と同じ見張り役付きで起動し直す。"""
    respawn = shutil.which("lwrespawn")
    command = [respawn, PANEL_BINARY] if respawn else [PANEL_BINARY]
    subprocess.Popen(command, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def effective_panel_height() -> int:
    """分割時に窓が使えない上部の高さ。パネル(wf-panel-pi)がない端末では0。"""
    if not shutil.which("wf-panel-pi"):
        return 0
    return configured_int(PANEL_HEIGHT_SETTING, DEFAULT_PANEL_HEIGHT, 0, MAX_PANEL_HEIGHT)


def detect_display() -> tuple[int, int]:
    """labwcの出力から画面サイズ(幅, 高さ)を取得する。複数画面・拡大・回転は未対応。"""
    try:
        outputs = json.loads(subprocess.check_output(["wlr-randr", "--json"], text=True, timeout=10))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RuntimeError("画面サイズを取得できません。--widthと--heightで指定してください") from exc
    outputs = [item for item in outputs if item.get("enabled")]
    if len(outputs) != 1:
        raise RuntimeError("有効な画面が1つではありません。複数画面は未対応です")
    output = outputs[0]
    if output.get("scale", 1) != 1 or output.get("transform", "normal") != "normal":
        raise RuntimeError("画面の拡大率が1.0でない、または回転している構成は未対応です")
    mode = next((item for item in output.get("modes", []) if item.get("current")), None)
    if not mode:
        raise RuntimeError("現在の画面モードを取得できません。--widthと--heightで指定してください")
    return int(mode["width"]), int(mode["height"])


def resolve_display(args: argparse.Namespace) -> tuple[int, int]:
    """画面サイズ(幅, 高さ)を返す。--widthと--heightの両方があればそれを使い、なければ自動取得する。"""
    if args.width and args.height:
        return int(args.width), int(args.height)
    if args.width or args.height:
        raise RuntimeError("--widthと--heightは両方指定してください")
    return detect_display()


class UnsupportedDesktopError(RuntimeError):
    """配置機能を利用できないデスクトップ環境を表す。"""


def preflight() -> dict[str, str]:
    """操作対象のlabwcセッションを確認し、labwcへ渡す環境変数を返す。"""
    if not all(shutil.which(tool) for tool in ("labwc", "wtype", "wlrctl")) or not os.environ.get("WAYLAND_DISPLAY"):
        raise UnsupportedDesktopError("labwcのWaylandセッションとwtype・wlrctlが必要です")
    try:
        pids = subprocess.check_output(["pgrep", "-u", str(os.getuid()), "-x", "labwc"], text=True, timeout=5).split()
    except subprocess.CalledProcessError:
        pids = []
    if len(pids) != 1:
        raise RuntimeError("操作対象のlabwcセッションを一意に決められません")
    return dict(os.environ, LABWC_PID=pids[0])


def user_unit_exists(unit: str) -> bool:
    """ユーザーのsystemdにunitがあるか確認する。"""
    result = subprocess.run(["systemctl", "--user", "cat", unit], capture_output=True, check=False, timeout=10)
    return result.returncode == 0
