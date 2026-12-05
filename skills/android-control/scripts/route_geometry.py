"""ルートの形と地点の位置関係を計算する。通信をしない純粋な関数だけを置く。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise

EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True)
class Point:
    """緯度経度の1点。"""

    lat: float
    lon: float


@dataclass(frozen=True)
class Place:
    """検索で見つかった施設。"""

    name: str
    point: Point


@dataclass(frozen=True)
class Route:
    """道路沿いの経路。leg_ends_m は経由地・目的地に着くまでの道のり（先頭からの累計）。"""

    points: tuple[Point, ...]
    leg_ends_m: tuple[float, ...]


@dataclass(frozen=True)
class RoutePlace:
    """ルート沿いの施設。ahead_m は現在地からの道のり、offset_m はルートからの距離。"""

    place: Place
    ahead_m: float
    offset_m: float
    leg_index: int


def distance_m(first: Point, second: Point) -> float:
    """2点間の大圏距離。"""
    lat1, lat2 = math.radians(first.lat), math.radians(second.lat)
    dlat = lat2 - lat1
    dlon = math.radians(second.lon - first.lon)
    chord = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(chord))


def cumulative_m(points: tuple[Point, ...]) -> list[float]:
    """先頭から各点までの道のり。"""
    totals = [0.0]
    for previous, current in pairwise(points):
        totals.append(totals[-1] + distance_m(previous, current))
    return totals


def sample_ahead(route: Route, interval_m: float, ahead_limit_m: float) -> list[Point]:
    """検索に使う折れ線。点が多いと検索の要求が長くなるため、間隔をあけて先の方まで間引く。"""
    totals = cumulative_m(route.points)
    sampled: list[Point] = []
    next_at_m = 0.0
    for point, along_m in zip(route.points, totals, strict=True):
        if along_m > ahead_limit_m:
            break
        if along_m >= next_at_m:
            sampled.append(point)
            next_at_m = along_m + interval_m
    return sampled


def leg_index_at(route: Route, along_m: float) -> int:
    """その道のりの地点が、何番目の経由地の手前にあるか。"""
    return sum(1 for end_m in route.leg_ends_m[:-1] if end_m < along_m)


def locate(route: Route, place: Place, totals: list[float]) -> RoutePlace:
    """施設に最も近いルート上の点で、道のりとルートからの距離を決める。"""
    offsets = [distance_m(point, place.point) for point in route.points]
    nearest = min(range(len(offsets)), key=offsets.__getitem__)
    ahead_m = totals[nearest]
    return RoutePlace(place, ahead_m, offsets[nearest], leg_index_at(route, ahead_m))


def nearest_ahead(route: Route, places: list[Place], max_offset_m: float, limit: int) -> list[RoutePlace]:
    """ルートから max_offset_m 以内で、現在地より先にある施設を、道のりの近い順に limit 件返す。"""
    if not route.points:
        return []
    totals = cumulative_m(route.points)
    located = [locate(route, place, totals) for place in places]
    ahead = [item for item in located if item.offset_m <= max_offset_m and item.ahead_m > 0]
    return sorted(ahead, key=lambda item: item.ahead_m)[:limit]
