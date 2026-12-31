#!/usr/bin/env python3
"""チャットブリッジに頼んで、家族のチャットへメッセージを送る。"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import yaml

CONFIG_DIRECTORY = Path("~/.config/argos/chat-bridge")
DEFAULT_API_PORT = 8771
API_TOKEN_NAME = "CHAT_BRIDGE_API_TOKEN"
# ブリッジはチャットの返事を10秒待つ。それより長く待ち、届いたか分からないことを受け取れるようにする。
REQUEST_TIMEOUT_SECONDS = 14


class SendError(Exception):
    """送れなかった。message は利用者への説明に使う。"""


@dataclass(frozen=True)
class BridgeEndpoint:
    """チャットブリッジの接続先。"""

    base_url: str
    token: str


def load_endpoint(directory: Path) -> BridgeEndpoint:
    """ブリッジと同じ設定から、接続先とトークンを読む。"""
    try:
        config = yaml.safe_load((directory / "config.yaml").read_text(encoding="utf-8"))
        lines = (directory / "secrets.env").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as failure:
        raise SendError(f"チャットブリッジの設定を読めないよ（{directory}: {failure!r}）") from failure
    port = config.get("api_port", DEFAULT_API_PORT) if isinstance(config, dict) else DEFAULT_API_PORT
    tokens = [line.partition("=")[2].strip() for line in lines if line.partition("=")[0].strip() == API_TOKEN_NAME]
    return BridgeEndpoint(f"http://127.0.0.1:{port}", tokens[-1] if tokens else "")


def _call(endpoint: BridgeEndpoint, path: str, body: Mapping[str, str] | None = None) -> Mapping[str, object]:
    """ブリッジを呼び、返ってきた JSON を返す。body があれば POST にする。"""
    url = endpoint.base_url + path
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {endpoint.token}"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as failure:
        raise SendError(_refused_message(failure)) from failure
    except TimeoutError as failure:
        raise SendError("届いたか分からないよ。チャットを確かめてね。") from failure
    except (OSError, ValueError) as failure:
        raise SendError(f"送れなかったよ。チャットブリッジにつながらない（{url}: {failure!r}）") from failure
    if not isinstance(payload, dict):
        raise SendError(f"チャットブリッジの応答が正しくないよ（{url}）")
    return payload


def _refused_message(failure: urllib.error.HTTPError) -> str:
    """ブリッジが返した失敗を、利用者への説明にする。"""
    if failure.code == HTTPStatus.GATEWAY_TIMEOUT:
        return "届いたか分からないよ。チャットを確かめてね。"
    try:
        reason = str(json.loads(failure.read())["error"])
    except (OSError, ValueError, KeyError, TypeError):
        reason = f"HTTP {failure.code}"
    return f"送れなかったよ。{reason}"


def list_destinations(endpoint: BridgeEndpoint) -> list[str]:
    """選べる宛先の名前と呼び方を返す。"""
    names = _call(endpoint, "/v1/destinations").get("destinations")
    return [str(name) for name in names] if isinstance(names, list) else []


def send(endpoint: BridgeEndpoint, destination: str, text: str) -> str:
    """宛先へ送り、読み上げる文を返す。"""
    sent = _call(endpoint, "/v1/messages", {"destination": destination, "text": text})
    # 「お母さん」のような呼び方で頼まれても、登録した名前で答え、取り違えに気づけるようにする。
    return f"{sent.get('destination', destination)}に「{text}」と送ったよ。"


def main(argv: list[str] | None = None) -> int:
    """送った結果か宛先の一覧を標準出力に出す。できなければ理由を標準エラーに出して 1 を返す。"""
    parser = argparse.ArgumentParser(description="家族のチャットへメッセージを送る")
    parser.add_argument("--list", action="store_true", help="宛先の名前を1行に1つ出す")
    parser.add_argument("--destination", default="", help="宛先の名前")
    parser.add_argument("--text", default="", help="送る文")
    options = parser.parse_args(argv)
    directory = CONFIG_DIRECTORY.expanduser()
    if options.list and not directory.exists():
        # ブリッジを使わない環境では、宛先がないだけで失敗ではない。
        return 0
    try:
        endpoint = load_endpoint(directory)
        lines = list_destinations(endpoint) if options.list else [send(endpoint, options.destination, options.text)]
    except SendError as failure:
        print(failure, file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
