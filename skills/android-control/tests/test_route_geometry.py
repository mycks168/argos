"""ルートの形と施設の位置関係の計算を検証する。"""

from __future__ import annotations

from itertools import pairwise

import pytest
from route_geometry import (
    Place,
    Point,
    Route,
    cumulative_m,
    distance_m,
    leg_index_at,
    nearest_ahead,
    sample_ahead,
)

# 緯度 0.001 度はおよそ 111m。経度 139 付近を北へ進む直線のルートを作る。
METERS_PER_MILLIDEGREE = 111.2
STEPS = 20
BASE = Point(35.0, 139.0)


def straight_route() -> Route:
    """北へ約 2.2km、途中（約 1.1km）に経由地がある直線のルート。"""
    points = tuple(Point(BASE.lat + step * 0.001, BASE.lon) for step in range(STEPS + 1))
    total = cumulative_m(points)[-1]
    return Route(points, (total / 2, total))


def test_distance_matches_known_scale() -> None:
    """緯度 0.001 度でおよそ 111m。"""
    assert distance_m(BASE, Point(BASE.lat + 0.001, BASE.lon)) == pytest.approx(METERS_PER_MILLIDEGREE, rel=0.01)
    assert distance_m(BASE, BASE) == 0


def test_sample_ahead_thins_points_and_stops_at_limit() -> None:
    """間隔をあけて間引き、先の上限で打ち切る。"""
    sampled = sample_ahead(straight_route(), interval_m=500, ahead_limit_m=1500)
    assert sampled[0] == BASE
    assert len(sampled) == 3
    assert all(distance_m(first, second) >= 500 for first, second in pairwise(sampled))


def test_leg_index_counts_passed_waypoints() -> None:
    """経由地より手前は 0、先は 1。"""
    route = straight_route()
    assert leg_index_at(route, 100) == 0
    assert leg_index_at(route, route.leg_ends_m[0] + 100) == 1


def test_nearest_ahead_filters_offset_and_behind_and_orders() -> None:
    """ルートから遠いもの・現在地より後ろのものを除き、道のりの近い順に上限まで返す。"""
    east_100m = 0.0011
    places = [
        Place("遠い", Point(BASE.lat + 0.015, BASE.lon)),
        Place("近い", Point(BASE.lat + 0.005, BASE.lon + east_100m)),
        Place("ルートから外れる", Point(BASE.lat + 0.003, BASE.lon + 0.01)),
        Place("後ろ", Point(BASE.lat - 0.002, BASE.lon)),
        Place("中ほど", Point(BASE.lat + 0.012, BASE.lon)),
    ]
    found = nearest_ahead(straight_route(), places, max_offset_m=500, limit=2)
    assert [item.place.name for item in found] == ["近い", "中ほど"]
    assert found[0].offset_m == pytest.approx(100, rel=0.1)
    assert found[0].leg_index == 0
    assert found[1].leg_index == 1


def test_nearest_ahead_with_empty_route() -> None:
    """経路がなければ候補もない。"""
    assert nearest_ahead(Route((), ()), [Place("店", BASE)], 500, 3) == []
