"""アプリへの送信（IF-06）と、ナビの状態の保存を検証する。"""

from __future__ import annotations

from pathlib import Path

import app_client
import pytest
import trip_state
from app_client import AppCommand, EndpointError
from conftest import TOKEN, FakeApp
from trip_state import Candidate, KnownPlace, Trip, Trips


def test_send_posts_json_with_bearer_token(environ: dict[str, str], fake_app: FakeApp) -> None:
    """末尾の / を除いた URL に、トークンを付けて JSON を送る。"""
    endpoint = app_client.load_endpoint(environ)
    result = app_client.send(endpoint, AppCommand("navigate", {"destination": "箱根湯本駅", "waypoints": []}))
    assert result.ok
    assert fake_app.received == [{"command": "navigate", "destination": "箱根湯本駅", "waypoints": []}]
    assert fake_app.authorizations == [f"Bearer {TOKEN}"]


def test_send_returns_reason_of_refusal(environ: dict[str, str], fake_app: FakeApp) -> None:
    """HTTP エラーでも、アプリが返した理由を使う。"""
    fake_app.status = 409
    fake_app.reply = {"ok": False, "reason": "ナビ中ではありません"}
    result = app_client.send(app_client.load_endpoint(environ), AppCommand("stop_navigation"))
    assert not result.ok
    assert result.reason == "ナビ中ではありません"


@pytest.mark.parametrize("raw", [b"not json", b"[1]"])
def test_send_rejects_unexpected_reply(environ: dict[str, str], fake_app: FakeApp, raw: bytes) -> None:
    """JSON でない・形が違う応答は失敗にする。"""
    fake_app.raw_reply = raw
    assert not app_client.send(app_client.load_endpoint(environ), AppCommand("show_map")).ok


def test_send_reports_unreachable_app() -> None:
    """つながらないときは理由つきの失敗にする。"""
    result = app_client.send(app_client.Endpoint("http://127.0.0.1:9", "token"), AppCommand("show_map"))
    assert not result.ok
    assert "つながりません" in result.reason


def test_load_endpoint_requires_url_and_token(tmp_path: Path) -> None:
    """URL・トークンのファイル・トークンの中身がなければ設定の不足とする。"""
    with pytest.raises(EndpointError, match="URL"):
        app_client.load_endpoint({})
    missing = {"ARGOS_ANDROID_URL": "http://phone:8790", "ARGOS_ANDROID_TOKEN_FILE": str(tmp_path / "none")}
    with pytest.raises(EndpointError, match="読めません"):
        app_client.load_endpoint(missing)
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(EndpointError, match="空"):
        app_client.load_endpoint({**missing, "ARGOS_ANDROID_TOKEN_FILE": str(empty)})


def test_trip_round_trip_and_broken_file(tmp_path: Path) -> None:
    """保存した状態を読み戻せる。壊れていればナビなしとして扱う。"""
    path = trip_state.state_path({"ARGOS_ANDROID_STATE_PATH": str(tmp_path / "a" / "trip.json")})
    maps = Trip("箱根湯本駅", ("小田原駅",), (Candidate("ENEOS", 35.2, 139.1, 1),))
    car = Trip("道の駅もっくる新城", (), (), (KnownPlace("道の駅もっくる新城", 34.9, 137.5),))
    trips = Trips(maps, car, "car")
    trip_state.save(path, trips)
    assert trip_state.load(path) == trips
    assert trip_state.load(path).current == car
    path.write_text("{broken", encoding="utf-8")
    assert trip_state.load(path) == Trips()
    path.write_text('{"active": "boat", "maps": {"destination": "箱根湯本駅"}}', encoding="utf-8")
    assert trip_state.load(path) == Trips(Trip("箱根湯本駅"))
    assert trip_state.load(tmp_path / "missing.json") == Trips()
    assert trip_state.state_path({}).name == "android-trip.json"


def test_trips_switch_and_forget_maps() -> None:
    """片方を置き換えると、それが最後に使った方になる。マップを忘れると、車のナビが残っていればそちらになる。"""
    car = Trip("道の駅藤川宿")
    trips = Trips(Trip("箱根湯本駅")).updated("car", car)
    assert (trips.active, trips.current) == ("car", car)
    assert trips.with_current(Trip("熱海駅")).car == Trip("熱海駅")
    assert trips.without_maps() == Trips(Trip(), car, "car")
    assert Trips(Trip("箱根湯本駅")).without_maps() == Trips()


def test_car_places_take_stops_and_route_by_coordinates() -> None:
    """車のナビの経由地は、名前と座標の両方に入る。ルートは座標で引く。"""
    trip = Trip("目的地", ("経由",), (), (KnownPlace("経由", 35.1, 137.1), KnownPlace("目的地", 34.9, 137.5)))
    added = trip.with_stop(Candidate("ENEOS", 35.0, 137.2, 1))
    assert added.waypoints == ("経由", "ENEOS")
    assert added.places[1] == KnownPlace("ENEOS", 35.0, 137.2)
    assert added.route_queries() == ("34.900000,137.500000", ["35.100000,137.100000", "35.000000,137.200000"])
    assert Trip("箱根湯本駅", ("小田原駅",)).route_queries() == ("箱根湯本駅", ["小田原駅"])
    assert KnownPlace("家", 35.0, 137.0).as_command() == {"name": "家", "latitude": 35.0, "longitude": 137.0}


def test_send_reads_places(environ: dict[str, str], fake_app: FakeApp) -> None:
    """car_navi の応答から、場所の決まった地点と住所を読む。形が違えば失敗にする。"""
    fake_app.reply = {"ok": False, "reason": "車のナビがつながっていません", "places": [
        {"name": "道の駅藤川宿", "address": "愛知県岡崎市藤川町", "latitude": 34.9, "longitude": 137.2}]}
    endpoint = app_client.load_endpoint(environ)
    result = app_client.send(endpoint, AppCommand("car_navi", {"destination": "道の駅藤川宿"}))
    assert result == app_client.CommandResult(False, "車のナビがつながっていません",
                                              (KnownPlace("道の駅藤川宿", 34.9, 137.2),), ("愛知県岡崎市藤川町",))
    fake_app.reply = {"ok": True, "reason": "", "places": [{"name": "道の駅藤川宿"}]}
    assert app_client.send(endpoint, AppCommand("car_navi")).reason == "車の端末の応答の地点の形が違います"
    fake_app.reply = {"ok": True, "reason": "", "places": "なし"}
    assert app_client.send(endpoint, AppCommand("car_navi")).places == ()


def test_with_stop_inserts_by_leg_and_clears_candidates() -> None:
    """候補はルート上の位置の順に経由地へ入り、候補は空になる。"""
    trip = Trip("箱根湯本駅", ("小田原駅",), (Candidate("ENEOS", 35.123456789, 139.1, 0),))
    first = trip.with_stop(trip.candidates[0])
    assert first.waypoints == ("35.123457,139.100000", "小田原駅")
    assert first.candidates == ()
    last = trip.with_stop(Candidate("道の駅", 35.3, 139.2, 5))
    assert last.waypoints == ("小田原駅", "35.300000,139.200000")
