"""Waydroid の Android の窓を出し、描画サイズを調べて、必要ならサイズを変えて再起動する。"""

import subprocess
import time

from argos.tools.window_layout.desktop import (
    user_unit_exists,
)
from argos.tools.window_layout.geometry import Size
from argos.tools.window_layout.layout_settings import (
    ANDROID_VIEWS,
    RESTART_SERVICES_SETTING,
    VIEW_SETTING,
    setting,
)

FULL_UI_APP_ID = "Waydroid"


# app表示とfull表示で、ウィンドウの出現を待つ回数と1回の秒数。
SHOW_ATTEMPTS = 3


SHOW_WAIT_SECONDS = 15


# 再起動のあと、Waydroidのセッションが立ち上がるのを待つ秒数。
SESSION_START_WAIT_SECONDS = 90


# セッションを止めてからコンテナを再起動するまで、と再起動のあとに置く間。
RESTART_SETTLE_SECONDS = 2


LXC_ATTACH = ["sudo", "-n", "lxc-attach", "-P", "/var/lib/waydroid/lxc", "-n", "waydroid", "--"]


def android_size() -> Size | None:
    """WaydroidのAndroid描画サイズ(幅, 高さ)を返す。取得できなければNone。"""
    values: Size = []
    for prop in ("persist.waydroid.width", "persist.waydroid.height"):
        try:
            output = subprocess.check_output(["waydroid", "prop", "get", prop], text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        lines = output.strip().splitlines()
        digits = "".join(char for char in (lines[-1] if lines else "") if char.isdigit())
        if not digits:
            return None
        values.append(int(digits))
    return values if all(value > 0 for value in values) else None


def android_view() -> str:
    """Androidの見せ方(app/full)を返す。未設定はapp。不明な値は、黙って無視せず、エラーにする。"""
    view = setting(VIEW_SETTING).lower() or "app"
    if view not in ANDROID_VIEWS:
        raise RuntimeError(f"android_viewはapp/fullで指定してください: {view}")
    return view


def android_id(package: str) -> str:
    """Waydroidがウィンドウへ付けるapp_idを返す。fullなら、アプリによらず、Android全体で1つのウィンドウ。"""
    return FULL_UI_APP_ID if android_view() == "full" else f"waydroid.{package}"


def window_exists(match: str, *extra: str) -> bool:
    """指定条件のウィンドウがあるか確認する。"""
    return subprocess.run(["wlrctl", "toplevel", "find", match, *extra], check=False, timeout=5).returncode == 0


def container_frozen() -> bool:
    """Waydroidのコンテナが凍結中か確認する。状態が取れなければ凍結とみなさない。"""
    try:
        output = subprocess.check_output(["waydroid", "status"], text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.split()[:2] == ["Container:", "FROZEN"] for line in output.splitlines())


def wait_window(match: str, seconds: int) -> bool:
    """ウィンドウが現れるまで最大seconds秒待つ。"""
    for _ in range(seconds):
        if window_exists(match):
            return True
        time.sleep(1)
    return window_exists(match)


def start_android_app(package: str) -> None:
    """Androidの中で、指定アプリを前面に出す。full表示のとき、再起動後にホーム画面のままにならないように使う。"""
    subprocess.run(
        [*LXC_ATTACH, "am", "start", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", package],
        check=False,
        capture_output=True,
        timeout=20,
    )


def ensure_android(package: str, attempts: int = SHOW_ATTEMPTS, wait: int = SHOW_WAIT_SECONDS) -> None:
    """凍結の解除とAndroidのウィンドウ表示を保証する。

    app表示: `waydroid app launch` が、内部で凍結を解除してから、アプリを起動する。
    full表示: `waydroid show-full-ui` が、Android全体のウィンドウを出す。ウィンドウを新しく出したときは、
    アプリもAndroidの中で前面に出す。
    どちらも、起動成功でもホーム画面だけが出る場合があるため、ウィンドウの出現まで確認して再試行する。
    """
    match = "app_id:" + android_id(package)
    full = android_view() == "full"
    for _ in range(attempts):
        if not container_frozen() and window_exists(match):
            return
        if full:
            subprocess.run(["waydroid", "show-full-ui"], check=True, timeout=60)
        else:
            subprocess.run(["waydroid", "app", "launch", package], check=True, timeout=60)
        if wait_window(match, wait):
            if full:
                start_android_app(package)
            return
    raise RuntimeError(f"Androidのウィンドウ({package})を表示できませんでした")


def session_running() -> bool:
    """Waydroidのセッションが動いているか確認する。"""
    try:
        output = subprocess.check_output(["waydroid", "status"], text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.split()[:2] == ["Session:", "RUNNING"] for line in output.splitlines())


def restart_android(size: Size, wait: int = SESSION_START_WAIT_SECONDS) -> None:
    """Androidの描画サイズを変えてWaydroidを再起動する。ナビなど実行中のAndroid側の処理は中断される。

    描画サイズは再起動しないと反映されない。コンテナの再起動にsudoが必要なため、
    パスワードなしで実行できない環境ではエラーにする。関連するユーザーサービス
    （GPS中継など）は、設定のrestart_servicesに書かれたものを止めてから、起動後に再開する。
    """
    services = [unit.strip() for unit in setting(RESTART_SERVICES_SETTING).split(",") if unit.strip()]
    for unit in services:
        subprocess.run(["systemctl", "--user", "stop", unit], check=False, timeout=30)
    subprocess.run(["waydroid", "prop", "set", "persist.waydroid.width", str(size[0])], check=True, timeout=30)
    subprocess.run(["waydroid", "prop", "set", "persist.waydroid.height", str(size[1])], check=True, timeout=30)
    subprocess.run(["waydroid", "session", "stop"], check=False, timeout=60)
    time.sleep(RESTART_SETTLE_SECONDS)
    try:
        subprocess.run(["sudo", "-n", "systemctl", "restart", "waydroid-container"], check=True, timeout=120)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("Waydroidのコンテナを再起動できません。パスワードなしのsudoが必要です") from exc
    time.sleep(RESTART_SETTLE_SECONDS)
    if user_unit_exists("waydroid-session.service"):
        subprocess.run(["systemctl", "--user", "start", "waydroid-session.service"], check=True, timeout=60)
    else:
        subprocess.Popen(["waydroid", "session", "start"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(wait):
        if session_running():
            break
        time.sleep(1)
    else:
        raise RuntimeError("Waydroidのセッションが再起動後に立ち上がりませんでした")
    for unit in services:
        subprocess.run(["systemctl", "--user", "start", unit], check=False, timeout=30)
