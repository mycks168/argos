#!/usr/bin/env python3
"""ARGOS の会話スロットを、名前か向き（次・前）で切り替える。"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

from argos.yaml_config import project_environment

DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = "8765"
REQUEST_TIMEOUT_SECONDS = 5
# 未読の応答は、話しかけた端末で ARGOS が続けて読むので、切り替えでは鳴らさずに残してもらう。
KEEP_UNREAD = "?unread=keep"


class SlotError(Exception):
    """スロットを切り替えられなかった。message は利用者への説明に使う。"""


@dataclass(frozen=True)
class Slot:
    """会話スロット。"""

    name: str
    provider: str


@dataclass(frozen=True)
class SlotListing:
    """スロットの一覧と、今のスロット。"""

    slots: tuple[Slot, ...]
    current: Slot


class SlotApi:
    """ARGOS のスロット API の呼び出し。"""

    def __init__(self, environ: Mapping[str, str]) -> None:
        """ARGOS と同じ設定から、接続先とトークンを決める。"""
        host = environ.get("ARGOS_DASHBOARD_HOST") or DEFAULT_DASHBOARD_HOST
        port = environ.get("ARGOS_DASHBOARD_PORT") or DEFAULT_DASHBOARD_PORT
        self._base_url = f"http://{host}:{port}/api/terminal/slots"
        self._token = environ.get("ARGOS_DASHBOARD_TOKEN", "")

    def listing(self) -> SlotListing:
        """スロットの一覧を取る。"""
        return self._call("", None)

    def select(self, slot: Slot) -> SlotListing:
        """指定したスロットへ切り替える。"""
        return self._call(f"/select{KEEP_UNREAD}", {"name": slot.name, "provider": slot.provider})

    def move(self, direction: str) -> SlotListing:
        """次（next）か前（previous）のスロットへ切り替える。"""
        return self._call(f"/{direction}{KEEP_UNREAD}", {})

    def _call(self, path: str, body: Mapping[str, str] | None) -> SlotListing:
        """API を呼び、返ってきた一覧を読む。body が None なら GET、あれば POST にする。"""
        url = self._base_url + path
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        if self._token:
            request.add_header("Authorization", f"Bearer {self._token}")
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))
            slots = tuple(Slot(str(item["name"]), str(item["provider"])) for item in payload["slots"])
            return SlotListing(slots, Slot(str(payload["current"]["name"]), str(payload["current"]["provider"])))
        except urllib.error.HTTPError as failure:
            raise SlotError(f"スロットを操作できなかったよ（{url}: HTTP {failure.code}）") from failure
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError) as failure:
            raise SlotError(f"ARGOS から正しい応答がなかったよ（{url}: {failure!r}）") from failure


def select_by_name(api: SlotApi, name: str) -> str:
    """名前が一致するスロットへ切り替え、読み上げる文を返す。1つに決まらなければ SlotError。"""
    listing = api.listing()
    matches = [slot for slot in listing.slots if slot.name == name]
    if len(matches) != 1:
        raise SlotError(f"「{name}」という名前のスロットが{len(matches)}個あって、1つに決められないよ")
    if matches[0] == listing.current:
        return f"もう{name}になってるよ。"
    return _switched_message(api.select(matches[0]))


def _switched_message(listing: SlotListing) -> str:
    """切り替えた結果を、読み上げる文にする。"""
    return f"{listing.current.name}に切り替えたよ。"


def main(argv: list[str] | None = None) -> int:
    """切り替えた結果を標準出力に出す。できなければ理由を標準エラーに出して 1 を返す。"""
    parser = argparse.ArgumentParser(description="ARGOSの会話スロットを切り替える")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--name", help="スロットの名前")
    target.add_argument("--direction", choices=("next", "previous"), help="次か前")
    options = parser.parse_args(argv)
    api = SlotApi(project_environment())
    try:
        message = select_by_name(api, options.name) if options.name else _switched_message(api.move(options.direction))
    except SlotError as failure:
        print(failure, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
