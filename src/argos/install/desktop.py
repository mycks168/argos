"""デスクトップとの連携（画面配置のサービス・labwc のキーとタッチ・Waydroid の sudoers・Chromium のポリシー）。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from argos.config.input_profiles import parse_profiles, product_id
from argos.install.configure import WINDOW_LAYOUT_KEY
from argos.install.plan import (
    InstallPlan,
)
from argos.install.system_commands import (
    PUBLIC_FILE_MODE,
    CommandRunner,
    run_user_systemctl,
)
from argos.yaml_config import load_yaml_environment

WINDOW_LAYOUT_SERVICE = "argos-window-layout"


WATCHDOG_SERVICE = "argos-waydroid-watchdog"


# ARGOSはWaydroidへ lxc-attach を頻繁に送る（GPS中継は毎秒、見張りや通知の確認は数秒おき）。
# そのたびにsudoの実行記録とセッションの記録がjournalに残り、SDカードへの書き込みが増えるので、
# lxc-attachに限って、成功した実行の記録を残さない。拒否などの失敗は、これまでどおり記録される。
# sudoers は visudo の規則どおり root だけが読める
SUDOERS_FILE_MODE = "0440"
QUIET_LXC_SUDOERS_PATH = Path("/etc/sudoers.d/argos-lxc-attach")


QUIET_LXC_SUDOERS_CONTENT = (
    "# ARGOS: Waydroidへ頻繁に送るlxc-attachの実行記録を残さない（SDカードへの書き込みを減らす）\n"
    "Defaults!/usr/bin/lxc-attach !log_allowed, !pam_session\n"
)


# BluetoothメディアボタンのPTTに使うキー。ARGOSは入力デバイスを直接読むが、同じキーが
# labwc経由でフォーカス中のWaydroidにも届き、再生ボタンの長押しでGeminiが起動してしまう。
# labwcのキー割り当てにすると、labwcがキーを受け取ってアプリへ渡さなくなる。
PTT_BLUETOOTH_MAC_KEY = "ARGOS_PTT_BLUETOOTH_MAC"


MEDIA_KEYS = ("XF86AudioPlay", "XF86AudioNext", "XF86AudioPrev")


# USBメディアノブのキー。ARGOSが音量・録音・スロット切り替えに使うため、labwcの標準の
# 音量操作やWaydroidへは渡さない。
PTT_KNOB_DEVICE_KEY = "ARGOS_PTT_KNOB_DEVICE"


KNOB_KEYS = ("XF86AudioMute", "XF86AudioRaiseVolume", "XF86AudioLowerVolume", "XF86AudioNext", "XF86AudioPrev")


CHROMIUM_POLICY_TARGETS = (
    Path("/etc/chromium/policies/managed/argos-dashboard.json"),
    Path("/etc/chromium-browser/policies/managed/argos-dashboard.json"),
)


def apply_window_layout_choice(
    plan: InstallPlan,
    config_path: Path,
    *,
    runner: CommandRunner = subprocess.run,
    output_func: Callable[[str], None] = print,
) -> None:
    """画面分割の回答に合わせて、配置復元サービスを有効化または無効化する。

    既定では有効化しない任意サービスのため、対話設定で回答した場合だけ切り替える。
    """
    if not any(service.name == WINDOW_LAYOUT_SERVICE for service in plan.services):
        return
    unit = f"{WINDOW_LAYOUT_SERVICE}.service"
    watchdog = f"{WATCHDOG_SERVICE}.service"
    has_watchdog = any(service.name == WATCHDOG_SERVICE for service in plan.services)
    if load_yaml_environment(config_path).get(WINDOW_LAYOUT_KEY, "").strip():
        if has_watchdog:
            run_user_systemctl(plan.account, ["enable", "--now", watchdog], runner=runner)
        install_quiet_lxc_sudoers(runner=runner, output_func=output_func)
        for tool in ("waydroid", "labwc"):
            if not shutil.which(tool):
                output_func(f"警告: {tool}が見つかりません。画面分割にはWaydroidとlabwcが必要です")
        run_user_systemctl(plan.account, ["enable", "--now", unit], runner=runner)
        enable_multitouch(plan, runner=runner, output_func=output_func)
        if load_yaml_environment(config_path).get(PTT_BLUETOOTH_MAC_KEY, "").strip():
            block_media_keys_for_apps(plan, runner=runner, output_func=output_func)
    else:
        # 画面分割を使わない端末でも毎回通る後始末なので、失敗してもインストールは止めない。
        for name in ((watchdog,) if has_watchdog else ()) + (unit,):
            try:
                run_user_systemctl(plan.account, ["disable", "--now", name], runner=runner)
            except subprocess.CalledProcessError as exc:
                output_func(f"警告: {name}を無効化できませんでした。必要なら手動で確認してください: {exc}")


def apply_knob_key_choice(
    plan: InstallPlan,
    config_path: Path,
    *,
    runner: CommandRunner = subprocess.run,
    output_func: Callable[[str], None] = print,
) -> None:
    """USBメディアノブを設定していれば、ノブのキーをlabwcで受け取ってアプリやOSへ渡さない。

    labwcの標準の割り当てはミュート・音量キーでOSの音量を変えるため、画面分割の有無によらず止める。
    """
    values = load_yaml_environment(config_path)
    knob_id = values.get(PTT_KNOB_DEVICE_KEY, "").strip()
    profiles = parse_profiles(values.get("ARGOS_PTT_DEVICES_JSON", "[]"))
    if knob_id and not any(profile.id == product_id(knob_id) for profile in profiles):
        block_media_keys_for_apps(plan, keys=KNOB_KEYS, runner=runner, output_func=output_func)


def install_quiet_lxc_sudoers(
    *,
    runner: CommandRunner = subprocess.run,
    output_func: Callable[[str], None] = print,
    path: Path = QUIET_LXC_SUDOERS_PATH,
) -> None:
    """lxc-attachの成功した実行をsudoのログに残さない設定を置く。

    書き方の誤りでsudoそのものが使えなくならないよう、visudoで確認してから置く。
    失敗してもARGOSは動くので、警告だけ出してインストールは続ける。
    """
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as fp:
        fp.write(QUIET_LXC_SUDOERS_CONTENT)
        temp_path = fp.name
    try:
        runner(["sudo", "visudo", "-cf", temp_path], check=True)
        runner(["sudo", "install", "-m", SUDOERS_FILE_MODE, "-o", "root", "-g", "root", temp_path, str(path)], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        output_func(f"警告: {path}を置けませんでした。lxc-attachの実行記録がjournalに残ります: {exc}")
    finally:
        Path(temp_path).unlink(missing_ok=True)


def enable_multitouch(plan: InstallPlan, *, runner: CommandRunner = subprocess.run, output_func: Callable[[str], None] = print) -> None:
    """labwcのタッチをマウス変換から外し、Androidでピンチ操作できるようにする。

    labwcの既定は変換なしなので、rc.xmlに明示的なmouseEmulation="yes"がある場合だけ
    "no"へ変える。変更前にバックアップを残し、コメントなど他の記述は保つ。
    """
    config = Path(plan.service_home) / ".config/labwc/rc.xml"
    if not config.is_file():
        return
    text = config.read_text(encoding="utf-8")
    try:
        touches = [node for node in ET.fromstring(text).iter() if str(node.tag).rpartition("}")[2] == "touch"]
    except ET.ParseError:
        output_func(f"警告: {config}を解析できないため、タッチ設定は変更しません")
        return
    if not any(node.get("mouseEmulation") == "yes" for node in touches):
        return
    backup = config.with_name(config.name + ".before-argos-touch")
    if not backup.exists():
        shutil.copy2(config, backup)
        if os.geteuid() == 0:
            shutil.chown(backup, plan.service_user, plan.service_group)
    pattern = re.compile(r"""(<touch\b[^>]*?\bmouseEmulation\s*=\s*)(["'])yes\2""")
    config.write_text(pattern.sub(r"\1\2no\2", text), encoding="utf-8")
    # labwcはSIGHUPで設定を再読み込みする。起動していなければ次回起動時に反映される。
    runner(["pkill", "-HUP", "-u", plan.service_user, "-x", "labwc"], check=False)
    output_func(f"タッチをマウス変換から外しました（ピンチ操作用）。元の設定: {backup}")


def block_media_keys_for_apps(
    plan: InstallPlan,
    *,
    keys: tuple[str, ...] = MEDIA_KEYS,
    runner: CommandRunner = subprocess.run,
    output_func: Callable[[str], None] = print,
) -> None:
    """メディアキー（既定は再生・次・前）をlabwcで受け取り、Waydroidなどのアプリへ渡さないようにする。

    何もしないコマンドを割り当てたキーは、labwcが受け取ってアプリへ渡さない。
    labwcはキー割り当てが1つもないと標準の割り当てを使うため、割り当てがない場合は
    標準を残す<default/>も足す。割り当て済みのキーは変えず、変更前にバックアップを残す。
    """
    config = Path(plan.service_home) / ".config/labwc/rc.xml"
    if not config.is_file():
        return
    text = config.read_text(encoding="utf-8")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        output_func(f"警告: {config}を解析できないため、メディアキーの設定は変更しません")
        return
    nodes = [node for node in root.iter() if str(node.tag).rpartition("}")[2] in {"keybind", "default"}]
    bound = {node.get("key") for node in nodes}
    missing = [key for key in keys if key not in bound]
    if not missing:
        return
    lines = [] if nodes else ["\t\t<default />"]
    lines += [f'\t\t<keybind key="{key}"><action name="Execute" command="true" /></keybind>' for key in missing]
    block = "\n".join(["\t\t<!-- ARGOS: PTTのメディアキーをWaydroidやOSの音量操作へ渡さない -->", *lines]) + "\n"
    keyboard = re.search(r"<keyboard\s*/>|</keyboard>", text)
    if keyboard is None:
        closing = text.rfind("</openbox_config>")
        if closing < 0:
            output_func(f"警告: {config}の構成が想定と違うため、メディアキーの設定は変更しません")
            return
        text = text[:closing] + "\t<keyboard>\n" + block + "\t</keyboard>\n" + text[closing:]
    elif keyboard.group(0) == "</keyboard>":
        # </keyboard>の前が字下げだけなら、行頭へ入れて字下げを二重にしない。
        line_start = text.rfind("\n", 0, keyboard.start()) + 1
        if text[line_start : keyboard.start()].strip():
            text = text[: keyboard.start()] + block + "\t" + text[keyboard.start() :]
        else:
            text = text[:line_start] + block + text[line_start:]
    else:
        text = text[: keyboard.start()] + "<keyboard>\n" + block + "\t</keyboard>" + text[keyboard.end() :]
    backup = config.with_name(config.name + ".before-argos-media-keys")
    if not backup.exists():
        shutil.copy2(config, backup)
        if os.geteuid() == 0:
            shutil.chown(backup, plan.service_user, plan.service_group)
    config.write_text(text, encoding="utf-8")
    # labwcはSIGHUPで設定を再読み込みする。起動していなければ次回起動時に反映される。
    runner(["pkill", "-HUP", "-u", plan.service_user, "-x", "labwc"], check=False)
    output_func(f"メディアキーをWaydroidへ渡さないようにしました。元の設定: {backup}")


def install_chromium_policy(project_dir: Path, *, runner: CommandRunner = subprocess.run) -> None:
    """Chromium kiosk向けの管理ポリシーをUbuntu/Raspberry Pi OS両方へ配置する。"""
    source = project_dir / "chromium" / "argos-dashboard.json"
    if not source.exists():
        return
    for target in CHROMIUM_POLICY_TARGETS:
        runner(["sudo", "install", "-D", "-m", PUBLIC_FILE_MODE, str(source), str(target)], check=True)
