"""入力機器の候補から、いま使えるものを選ぶ。"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Iterable
from pathlib import Path

log = logging.getLogger(__name__)



def select_available_input_device(devices: Iterable[str]) -> str:
    """候補から現在接続されているALSA入力デバイスを選ぶ。"""
    candidates = tuple(device for device in devices if device)
    if not candidates:
        raise ValueError("録音デバイス候補が空です")
    cards = _read_asound_cards()
    if not cards:
        return candidates[0]
    for device in candidates:
        card = _extract_card_name(device)
        if not card or _card_exists(cards, card):
            return device
    auto_devices = _list_capture_devices()
    if auto_devices:
        log.warning("録音デバイス候補が見つかりません。検出した入力デバイスを使います: %s", auto_devices[0])
        return auto_devices[0]
    log.warning("録音デバイス候補が見つかりません。先頭候補を使います: %s", candidates[0])
    return candidates[0]


def _read_asound_cards() -> str:
    """ALSAカード一覧を読み込む。"""
    try:
        return Path("/proc/asound/cards").read_text(encoding="utf-8")
    except OSError:
        return ""


def _extract_card_name(device: str) -> str:
    """ALSAデバイス文字列からCARD名を取り出す。"""
    marker = "CARD="
    if marker not in device:
        return ""
    rest = device.split(marker, 1)[1]
    return rest.split(",", 1)[0].strip()


def _card_exists(cards_text: str, card: str) -> bool:
    """ALSAカード一覧に指定カードが存在するか返す。"""
    if card.isdigit():
        return any(line.lstrip().startswith(f"{card} ") for line in cards_text.splitlines())
    return card in _asound_card_names(cards_text)


def _asound_card_names(cards_text: str) -> set[str]:
    """ALSAカード一覧から空白を除いたカード名を取り出す。"""
    names = set()
    for line in cards_text.splitlines():
        if "[" not in line or "]" not in line:
            continue
        name = line.split("[", 1)[1].split("]", 1)[0].strip()
        if name:
            names.add(name)
    return names


def _list_capture_devices() -> tuple[str, ...]:
    """arecord -l から録音可能なplughwデバイス候補を作る。"""
    try:
        result = subprocess.run(["arecord", "-l"], text=True, capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ()
    if result.returncode != 0:
        return ()
    devices = []
    for line in result.stdout.splitlines():
        parsed = _parse_arecord_capture_line(line)
        if parsed:
            devices.append(parsed)
    return tuple(devices)


def _parse_arecord_capture_line(line: str) -> str:
    """arecord -l のcard/device行からplughwデバイス文字列を作る。"""
    import re

    match = re.search(r"card\s+\d+:\s+([^\s\[]+).*device\s+(\d+):", line)
    if not match:
        return ""
    card, device = match.groups()
    return f"plughw:CARD={card},DEV={device}"
