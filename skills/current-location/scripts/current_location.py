#!/usr/bin/env python3
"""ARGOS が持っている現在地を答える。"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from argos.yaml_config import project_environment

DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = "8765"
LOCATION_TIMEOUT_SECONDS = 3
LOCAL_ZONE = ZoneInfo("Asia/Tokyo")
COORDINATE_DIGITS = 5


class LocationError(Exception):
    """現在地を取れなかった。message は読み上げに使う。"""


@dataclass(frozen=True)
class Location:
    """ARGOS のダッシュボードが返した現在地。"""

    lat: float
    lng: float
    updated_at: str
    source: str


def location_url(environ: Mapping[str, str]) -> str:
    """ARGOS と同じ設定から、現在地 API の URL を決める。"""
    host = environ.get("ARGOS_DASHBOARD_HOST") or DEFAULT_DASHBOARD_HOST
    port = environ.get("ARGOS_DASHBOARD_PORT") or DEFAULT_DASHBOARD_PORT
    return f"http://{host}:{port}/api/location"


def fetch_location(url: str, token: str) -> Location:
    """現在地 API に問い合わせる。

    閲覧キーを設定したダッシュボードはトークンがないと現在地を返さないため、トークンを付けて問い合わせる。
    """
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=LOCATION_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as failure:
        raise LocationError(f"ARGOS から現在地を取れなかったよ（{url}: HTTP {failure.code}）") from failure
    except (urllib.error.URLError, TimeoutError, ValueError) as failure:
        raise LocationError(f"ARGOS につながらなかったよ（{url}: {failure}）") from failure
    if not payload.get("available"):
        raise LocationError("今の場所がまだ分からないよ")
    return Location(float(payload["lat"]), float(payload["lng"]), str(payload.get("updated_at") or ""), str(payload.get("source") or ""))


def format_updated_at(updated_at: str) -> str:
    """ISO 形式の更新時刻を、日本時間の「月/日 時:分」にする。読めなければそのまま返す。"""
    try:
        moment = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return updated_at
    return moment.astimezone(LOCAL_ZONE).strftime("%m/%d %H:%M")


def describe(location: Location) -> str:
    """現在地を、エージェントにも読み上げにも使える1行にする。"""
    return (
        f"現在地は緯度 {location.lat:.{COORDINATE_DIGITS}f}、経度 {location.lng:.{COORDINATE_DIGITS}f}"
        f"（{format_updated_at(location.updated_at)} 更新、取得元 {location.source}）"
    )


def main() -> int:
    """現在地を標準出力に出す。取れなければ理由を標準エラーに出して 1 を返す。"""
    environ = project_environment()
    try:
        location = fetch_location(location_url(environ), environ.get("ARGOS_DASHBOARD_TOKEN", ""))
    except LocationError as failure:
        print(failure, file=sys.stderr)
        return 1
    print(describe(location))
    return 0


if __name__ == "__main__":
    sys.exit(main())
