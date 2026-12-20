"""現在地・目的地の座標・道路沿いの経路・施設を、ARGOS と外部の API から取る。"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

from http_json import HttpJsonError, request_json
from route_geometry import Place, Point, Route

DASHBOARD_HOST_ENV = "ARGOS_DASHBOARD_HOST"
DASHBOARD_PORT_ENV = "ARGOS_DASHBOARD_PORT"
DASHBOARD_TOKEN_ENV = "ARGOS_DASHBOARD_TOKEN"
OSRM_URL_ENV = "OSRM_URL"
DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = "8765"
# ダッシュボードの地図（map.html）と同じ既定値。
DEFAULT_OSRM_URL = "http://localhost:5001"
GSI_GEOCODE_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
LOCATION_TIMEOUT_SECONDS = 3.0
GEOCODE_TIMEOUT_SECONDS = 5.0
ROUTE_TIMEOUT_SECONDS = 10.0
# 公開の Overpass は混んでいると30秒を超えて返すことがある。
OVERPASS_TIMEOUT_SECONDS = 45.0
OVERPASS_QUERY_TIMEOUT_SECONDS = 40
OVERPASS_MAX_RESULTS = 100
COORDINATE_PATTERN = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class Category:
    """探す施設の種類。label は読み上げ用、selector は Overpass の条件。"""

    label: str
    selector: str


CATEGORIES = {
    "fuel": Category("ガソリンスタンド", 'nwr["amenity"="fuel"]'),
    "convenience": Category("コンビニ", 'nwr["shop"="convenience"]'),
    "restaurant": Category("飲食店", 'nwr["amenity"~"^(restaurant|fast_food)$"]'),
    "cafe": Category("カフェ", 'nwr["amenity"="cafe"]'),
    "toilets": Category("トイレ", 'nwr["amenity"="toilets"]'),
    "rest_area": Category("休憩所", 'nwr["highway"~"^(rest_area|services)$"]'),
}


class SearchError(Exception):
    """経路や施設を取れなかった。message は読み上げに使う。"""


@dataclass(frozen=True)
class Services:
    """使う API の場所。"""

    dashboard_url: str
    osrm_url: str
    geocode_url: str = GSI_GEOCODE_URL
    overpass_url: str = OVERPASS_URL
    # 閲覧キーを設定したダッシュボードは、トークンがないと現在地を返さない。
    dashboard_token: str = ""

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> Services:
        """ARGOS と同じ環境変数から決める。"""
        host = environ.get(DASHBOARD_HOST_ENV) or DEFAULT_DASHBOARD_HOST
        port = environ.get(DASHBOARD_PORT_ENV) or DEFAULT_DASHBOARD_PORT
        osrm_url = (environ.get(OSRM_URL_ENV) or DEFAULT_OSRM_URL).rstrip("/")
        return cls(f"http://{host}:{port}", osrm_url, dashboard_token=environ.get(DASHBOARD_TOKEN_ENV, ""))


def current_location(services: Services) -> Point:
    """ARGOS のダッシュボードが持つ現在地（car-logger から取ったもの）。"""
    payload = _get(services.dashboard_url + "/api/location", LOCATION_TIMEOUT_SECONDS, token=services.dashboard_token)
    if not isinstance(payload, dict) or not payload.get("available"):
        raise SearchError("今の場所が分からないよ")
    return Point(float(payload["lat"]), float(payload["lng"]))


def resolve(services: Services, query: str) -> Point:
    """「緯度,経度」はそのまま使い、地名は国土地理院の住所検索で座標にする。"""
    matched = COORDINATE_PATTERN.match(query)
    if matched:
        return Point(float(matched.group(1)), float(matched.group(2)))
    url = f"{services.geocode_url}?q={urllib.parse.quote(query, safe='')}"
    items = _get(url, GEOCODE_TIMEOUT_SECONDS)
    try:
        longitude, latitude = items[0]["geometry"]["coordinates"][:2]
        return Point(float(latitude), float(longitude))
    except (IndexError, KeyError, TypeError, ValueError) as failure:
        raise SearchError(f"「{query}」の場所が分からないよ") from failure


def fetch_route(services: Services, stops: list[Point]) -> Route:
    """OSRM で、現在地から経由地・目的地までの道路沿いの経路を取る。"""
    coordinates = ";".join(f"{stop.lon},{stop.lat}" for stop in stops)
    url = f"{services.osrm_url}/route/v1/driving/{coordinates}?overview=full&geometries=geojson"
    payload = _get(url, ROUTE_TIMEOUT_SECONDS)
    try:
        route = payload["routes"][0]
        points = tuple(Point(float(lat), float(lon)) for lon, lat in route["geometry"]["coordinates"])
        leg_ends: list[float] = []
        for leg in route["legs"]:
            leg_ends.append((leg_ends[-1] if leg_ends else 0.0) + float(leg["distance"]))
    except (IndexError, KeyError, TypeError, ValueError) as failure:
        raise SearchError("ルートを計算できなかったよ") from failure
    return Route(points, tuple(leg_ends))


def fetch_places(services: Services, category: Category, polyline: list[Point], radius_m: int) -> list[Place]:
    """折れ線から radius_m 以内の施設を Overpass で探す。名前のないものは読み上げられないので除く。"""
    around = ",".join(f"{point.lat:.5f},{point.lon:.5f}" for point in polyline)
    query = (f"[out:json][timeout:{OVERPASS_QUERY_TIMEOUT_SECONDS}];"
             f"{category.selector}(around:{radius_m},{around});out center {OVERPASS_MAX_RESULTS};")
    payload = _get(f"{services.overpass_url}?data={urllib.parse.quote(query, safe='')}", OVERPASS_TIMEOUT_SECONDS)
    elements = payload.get("elements", []) if isinstance(payload, dict) else []
    return [place for place in (_to_place(element) for element in elements) if place is not None]


def _to_place(element: dict) -> Place | None:
    """Overpass の要素を施設にする。way・relation は中心の座標を使う。

    同じチェーンが並ぶと聞き分けられないため、支店名があれば添える。
    """
    tags = element.get("tags") or {}
    name = " ".join(part for part in (tags.get("name") or tags.get("brand"), tags.get("branch")) if part)
    center = element.get("center") or element
    if not name or "lat" not in center or "lon" not in center:
        return None
    return Place(str(name), Point(float(center["lat"]), float(center["lon"])))


def _get(url: str, timeout_seconds: float, *, token: str = "") -> object:
    """通信の失敗を、読み上げられる SearchError にする。"""
    try:
        return request_json(url, timeout_seconds, token=token)
    except HttpJsonError as failure:
        raise SearchError(f"検索のサービスにつながらないよ（{failure}）") from failure
