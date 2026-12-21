"""現在地・ジオコーディング・経路・施設の取得を、通信を差し替えて検証する。"""

from __future__ import annotations

import urllib.parse

import pytest
import route_search
from http_json import HttpJsonError
from route_geometry import Point
from route_search import CATEGORIES, SearchError, Services

SERVICES = Services("http://argos:8765", "http://osrm:5001", "http://gsi/search", "http://overpass/api")
# 偽の通信に渡されたトークン。現在地の取得で認証を付けたかを確かめる。
sent_tokens: list[str] = []


def answer_with(monkeypatch: pytest.MonkeyPatch, replies: dict[str, object]) -> list[str]:
    """URL の先頭で応答を選ぶ。呼ばれた URL を返す。"""
    called: list[str] = []

    def fake(url: str, _timeout_seconds: float, *, token: str = "") -> object:
        """決めておいた応答を返し、送ったトークンを記録する。"""
        called.append(url)
        sent_tokens.append(token)
        for prefix, reply in replies.items():
            if url.startswith(prefix):
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise AssertionError(url)

    monkeypatch.setattr(route_search, "request_json", fake)
    return called


def test_services_from_environment() -> None:
    """ARGOS と同じ環境変数と既定値を使う。"""
    assert Services.from_environment({}) == Services("http://127.0.0.1:8765", "http://localhost:5001")
    custom = Services.from_environment({"ARGOS_DASHBOARD_HOST": "argos", "ARGOS_DASHBOARD_PORT": "9000",
                                        "OSRM_URL": "http://osrm:5000/"})
    assert (custom.dashboard_url, custom.osrm_url) == ("http://argos:9000", "http://osrm:5000")
    assert Services.from_environment({"ARGOS_DASHBOARD_TOKEN": "secret"}).dashboard_token == "secret"


def test_current_location(monkeypatch: pytest.MonkeyPatch) -> None:
    """ダッシュボードの現在地を使い、取れなければ読み上げられる失敗にする。"""
    answer_with(monkeypatch, {"http://argos": {"available": True, "lat": 35.1, "lng": 139.2}})
    assert route_search.current_location(SERVICES) == Point(35.1, 139.2)
    sent_tokens.clear()
    services = Services("http://argos:8765", "http://osrm:5001", dashboard_token="secret")
    assert route_search.current_location(services) == Point(35.1, 139.2)
    assert sent_tokens == ["secret"]
    answer_with(monkeypatch, {"http://argos": {"available": False}})
    with pytest.raises(SearchError, match="今の場所"):
        route_search.current_location(SERVICES)


def test_resolve_coordinates_and_place_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """座標はそのまま、地名は住所検索で座標にする。見つからなければ失敗。"""
    called = answer_with(monkeypatch, {"http://gsi": [{"geometry": {"coordinates": [139.1, 35.2]}}]})
    assert route_search.resolve(SERVICES, " 35.5, 139.5 ") == Point(35.5, 139.5)
    assert route_search.resolve(SERVICES, "箱根湯本駅") == Point(35.2, 139.1)
    assert urllib.parse.quote("箱根湯本駅") in called[0]
    answer_with(monkeypatch, {"http://gsi": []})
    with pytest.raises(SearchError, match="場所が分からない"):
        route_search.resolve(SERVICES, "どこか")


def test_fetch_route_reads_geometry_and_leg_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """OSRM の経路を緯度経度の順に直し、区間の終わりを累計にする。"""
    reply = {"routes": [{"geometry": {"coordinates": [[139.0, 35.0], [139.0, 35.1]]},
                         "legs": [{"distance": 100.0}, {"distance": 250.0}]}]}
    called = answer_with(monkeypatch, {"http://osrm": reply})
    route = route_search.fetch_route(SERVICES, [Point(35.0, 139.0), Point(35.05, 139.0), Point(35.1, 139.0)])
    assert route.points == (Point(35.0, 139.0), Point(35.1, 139.0))
    assert route.leg_ends_m == (100.0, 350.0)
    assert "/route/v1/driving/139.0,35.0;139.0,35.05;139.0,35.1?" in called[0]
    answer_with(monkeypatch, {"http://osrm": {"code": "NoRoute", "routes": []}})
    with pytest.raises(SearchError, match="ルート"):
        route_search.fetch_route(SERVICES, [Point(35.0, 139.0)])


def test_fetch_places_keeps_named_elements(monkeypatch: pytest.MonkeyPatch) -> None:
    """名前か座標のない要素を除き、way は中心の座標を使う。"""
    elements = [
        {"type": "node", "lat": 35.1, "lon": 139.1, "tags": {"name": "ENEOS 箱根店"}},
        {"type": "way", "center": {"lat": 35.2, "lon": 139.2}, "tags": {"brand": "出光", "branch": "湯本"}},
        {"type": "node", "lat": 35.3, "lon": 139.3, "tags": {}},
        {"type": "way", "tags": {"name": "座標なし"}},
    ]
    called = answer_with(monkeypatch, {"http://overpass": {"elements": elements}})
    places = route_search.fetch_places(SERVICES, CATEGORIES["fuel"], [Point(35.0, 139.0)], 500)
    assert [(place.name, place.point) for place in places] == [
        ("ENEOS 箱根店", Point(35.1, 139.1)), ("出光 湯本", Point(35.2, 139.2))]
    query = urllib.parse.unquote(called[0])
    assert 'nwr["amenity"="fuel"](around:500,35.00000,139.00000)' in query
    answer_with(monkeypatch, {"http://overpass": ["unexpected"]})
    assert route_search.fetch_places(SERVICES, CATEGORIES["fuel"], [Point(35.0, 139.0)], 500) == []


def test_network_failure_becomes_search_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """通信の失敗は、読み上げられる SearchError にする。"""
    answer_with(monkeypatch, {"http://argos": HttpJsonError("down")})
    with pytest.raises(SearchError, match="つながらない"):
        route_search.current_location(SERVICES)
