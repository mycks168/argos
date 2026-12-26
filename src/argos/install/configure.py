"""argos-install --configure の、実機ごとの config.yaml の対話での設定。"""

from __future__ import annotations

import getpass
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from argos.install.agent_slots import (
    ask_agent_slots,
    prepare_unified_slots_for_configure,
    restore_unified_slots_after_configure,
)
from argos.install.config_files import (
    ensure_agent_runner_token,
    ensure_dashboard_token,
)
from argos.install.prompts import (
    BoolAnswers,
    Prompt,
    ask_bool,
    ask_text,
    ask_url,
    unique,
)
from argos.install.system_commands import CommandRunner
from argos.yaml_config import load_yaml_environment, write_yaml_from_environment

WINDOW_LAYOUT_KEY = "ARGOS_WINDOW_LAYOUT_ANDROID_APP"


WINDOW_LAYOUT_STYLE_KEY = "ARGOS_WINDOW_LAYOUT_STYLE"


YIELD_TO_APPS_KEY = "AUDIO_YIELD_TO_APPS"


WAYDROID_APP_NAME = "Waydroid"


AGENT_RUNNER_LOCAL_URL = "http://127.0.0.1:28765"


# ALSA の一覧に出ても、録音・再生の機器として選ぶものではない名前。
ALSA_VIRTUAL_DEVICES = {"null", "pipewire", "pulse"}


@dataclass(frozen=True)
class AudioDeviceQuestion:
    """音声機器の質問。key は設定の項目、list_command は候補を出すコマンド（arecord -L など）。"""

    key: str
    label: str
    list_command: tuple[str, ...]


INPUT_DEVICE_QUESTION = AudioDeviceQuestion("AUDIO_INPUT_DEVICES", "入力マイク", ("arecord", "-L"))


OUTPUT_DEVICE_QUESTION = AudioDeviceQuestion("AUDIO_OUTPUT_DEVICE", "出力デバイス", ("aplay", "-L"))


def configure_config(
    config_path: Path,
    *,
    runner: CommandRunner = subprocess.run,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> None:
    """対話式に実機依存のconfig.yaml設定を更新する。"""
    values = load_yaml_environment(config_path)
    ensure_dashboard_token(values)
    ensure_agent_runner_token(values)
    output_func("ARGOS実機設定を行います。空入力なら現在値を維持します。")

    ask_url(values, "STT_GATEWAY_URL", "STTゲートウェイURL", input_func=input_func)
    ask_text(
        values,
        "STT_GATEWAY_BEARER_TOKEN",
        "STTゲートウェイ Bearerトークン",
        input_func=getpass.getpass,
    )
    ask_url(values, "VOICEVOX_URL", "VOICEVOX URL", input_func=input_func)
    ask_text(values, "VOICEVOX_BEARER_TOKEN", "VOICEVOX Bearerトークン", input_func=input_func)
    ask_url(values, "OSRM_URL", "OSRM URL", input_func=input_func)
    ask_url(values, "ARGOS_REMOTE_LOCATION_URL", "GPS API URL", input_func=input_func)
    ask_bool(values, "ARGOS_WAKEWORD_ENABLED", "ウェイクワードを有効にする", input_func=input_func)
    ask_bool(values, WINDOW_LAYOUT_KEY, "Waydroidと画面を並べて使う（Googleマップ、labwc専用）", answers=BoolAnswers("maps", ""), input_func=input_func)
    if values.get(WINDOW_LAYOUT_KEY):
        ask_layout_style(values, input_func=input_func)
    sync_waydroid_audio_priority(values)
    ask_bool(values, "ARGOS_AGENT_RUNNER_URL", "Agent Runnerを使う", answers=BoolAnswers(AGENT_RUNNER_LOCAL_URL, ""), input_func=input_func)
    ask_bool(values, "ARGOS_DASHBOARD_SSL", "ダッシュボードHTTPSを有効にする", input_func=input_func)
    slot_template = prepare_unified_slots_for_configure(values)
    ask_agent_slots(values, input_func=input_func, output_func=output_func)
    restore_unified_slots_after_configure(values, slot_template)
    ask_text(values, "ARGOS_PTT_GPIO", "PTT GPIO BCM番号。GPIOなしなら空欄", input_func=input_func)
    prompt = Prompt(input_func, output_func)
    ask_audio_device(values, INPUT_DEVICE_QUESTION, prompt, runner=runner)
    ask_audio_device(values, OUTPUT_DEVICE_QUESTION, prompt, runner=runner)

    write_yaml_from_environment(values, config_path)


def sync_waydroid_audio_priority(values: dict[str, str]) -> None:
    """Waydroidと並べて使うときは、ナビ音声と重ならないようARGOSの発話を保留する設定にする。

    並べて使わない設定に変えたときは、この設定が入れたWaydroidだけを外し、
    利用者が別に指定したアプリ名は残す。
    """
    apps = [name.strip() for name in values.get(YIELD_TO_APPS_KEY, "").split(",") if name.strip()]
    if values.get(WINDOW_LAYOUT_KEY):
        if WAYDROID_APP_NAME.lower() not in (name.lower() for name in apps):
            apps.append(WAYDROID_APP_NAME)
    else:
        apps = [name for name in apps if name.lower() != WAYDROID_APP_NAME.lower()]
    values[YIELD_TO_APPS_KEY] = ",".join(apps)


def ask_layout_style(values: dict[str, str], *, input_func: Callable[[str], str]) -> None:
    """画面配置の表示方式（overlay/split）を、番号または名前で選ぶ。空入力や不明な入力なら現在値を維持する。"""
    current = values.get(WINDOW_LAYOUT_STYLE_KEY, "") or "split"
    answer = input_func(f"表示方式 1=ダッシュボードに重ねる(overlay) 2=左右に分割(split) [{current}]: ").strip().lower()
    choice = {"1": "overlay", "overlay": "overlay", "2": "split", "split": "split"}.get(answer)
    if choice:
        values[WINDOW_LAYOUT_STYLE_KEY] = choice


def ask_audio_device(
    values: dict[str, str],
    question: AudioDeviceQuestion,
    prompt: Prompt,
    *,
    runner: CommandRunner = subprocess.run,
) -> None:
    """ALSAデバイス候補を表示して選択入力を受け付ける。"""
    current = values.get(question.key, "")
    candidates = list_alsa_devices(list(question.list_command), runner=runner)
    prompt.tell(f"{question.label}候補:")
    if candidates:
        for index, candidate in enumerate(candidates, 1):
            prompt.tell(f"  {index}. {candidate}")
    else:
        prompt.tell("  候補を取得できませんでした。直接入力できます。")
    answer = prompt.ask(f"{question.label}番号または直接入力 [{current or '未設定'}]: ").strip()
    if not answer:
        return
    if answer.isdigit() and 1 <= int(answer) <= len(candidates):
        values[question.key] = candidates[int(answer) - 1]
        return
    values[question.key] = answer


def list_alsa_devices(command: list[str], *, runner: CommandRunner = subprocess.run) -> list[str]:
    """arecord/aplayの出力からALSAデバイス名候補を抽出する。"""
    try:
        result = runner(command, check=False, capture_output=True, text=True)
    except OSError:
        return []
    if getattr(result, "returncode", 1) != 0:
        return []
    candidates: list[str] = []
    for line in (result.stdout or "").splitlines():
        stripped = line.strip()
        if not stripped or line.startswith(" ") or stripped.startswith("#"):
            continue
        if stripped in ALSA_VIRTUAL_DEVICES:
            continue
        candidates.append(stripped)
    return unique(candidates)
