"""車のナビへの送信と、送れないときの Google マップへの切り替えを検証する。"""

from __future__ import annotations

from pathlib import Path

import android_control
import pytest
import route_search
import trip_state
from conftest import FakeApp
from route_geometry import Point, Route
from trip_state import Candidate, KnownPlace, Trip, Trips

Capture = pytest.CaptureFixture[str]
Environ = dict[str, str]
SHINSHIRO = {"name": "道の駅もっくる新城", "address": "愛知県新城市八束穂",
             "latitude": 34.917943, "longitude": 137.533881}
SHINSHIRO_PLACE = KnownPlace("道の駅もっくる新城", 34.917943, 137.533881)
FUJIKAWA_PLACE = KnownPlace("道の駅藤川宿", 34.914399, 137.217124)
NOT_CONNECTED = {"ok": False, "reason": "車のナビがつながっていません"}


def run(capsys: Capture, environ: Environ, *argv: str) -> tuple[int, str]:
    """コマンドを実行し、終了コードと読み上げる文を返す。"""
    code = android_control.main(list(argv), environ)
    return code, capsys.readouterr().out.strip().splitlines()[-1]


def saved(environ: Environ) -> Trips:
    """保存されたナビの状態。"""
    return trip_state.load(Path(environ["ARGOS_ANDROID_STATE_PATH"]))


def remember(environ: Environ, trips: Trips) -> None:
    """ナビの状態を用意する。"""
    trip_state.save(Path(environ["ARGOS_ANDROID_STATE_PATH"]), trips)


def car_trip(*candidates: Candidate) -> Trip:
    """経由地1つつきで車のナビへ送ったナビ。"""
    return Trip("道の駅もっくる新城", ("道の駅藤川宿",), candidates, (FUJIKAWA_PLACE, SHINSHIRO_PLACE))


def test_navigate_sends_to_the_car_first(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """言われなければ車のナビに送り、住所を添えて読み上げ、場所の決まった地点を覚える。"""
    fake_app.replies["car_navi"] = {"ok": True, "reason": "", "places": [SHINSHIRO]}
    code, speech = run(capsys, environ, "navigate", "道の駅もっくる新城")
    assert code == 0
    assert speech == "道の駅もっくる新城（愛知県新城市八束穂）を車のナビに送ったよ。ナビの画面で開始を押してね。"
    assert fake_app.received == [{"command": "car_navi", "destination": "道の駅もっくる新城", "waypoints": []}]
    assert saved(environ) == Trips(car=Trip("道の駅もっくる新城", (), (), (SHINSHIRO_PLACE,)), active="car")


def test_navigate_falls_back_to_maps(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """車のナビに送れなければ、理由を添えて Google マップで案内する。"""
    fake_app.replies["car_navi"] = NOT_CONNECTED
    code, speech = run(capsys, environ, "navigate", "箱根湯本駅", "--waypoint", "小田原駅")
    assert code == 0
    assert speech == ("車のナビに送れなかったから（車のナビがつながっていません）、"
                      "Googleマップで箱根湯本駅へのナビを始めたよ。")
    assert fake_app.received[1] == {"command": "navigate", "destination": "箱根湯本駅", "waypoints": ["小田原駅"]}
    assert saved(environ) == Trips(Trip("箱根湯本駅", ("小田原駅",)))


def test_navigate_reports_when_both_fail(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """どちらにも送れなければ、両方の理由を読み上げる。"""
    fake_app.replies["car_navi"] = NOT_CONNECTED
    fake_app.replies["navigate"] = {"ok": False, "reason": "Google マップがありません"}
    code, speech = run(capsys, environ, "navigate", "箱根湯本駅")
    assert code == 1
    assert speech == ("車のナビにもGoogleマップにも送れなかったよ。車のナビがつながっていません。"
                      "ナビを開始できなかったよ。Google マップがありません")


def test_navigate_to_the_car_only(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """「車のナビで」と言われたら、送れなくても Google マップは使わない。"""
    fake_app.replies["car_navi"] = NOT_CONNECTED
    assert run(capsys, environ, "navigate", "箱根湯本駅", "--target", "car") == (
        1, "車のナビに送れなかったよ。車のナビがつながっていません。")
    assert [command["command"] for command in fake_app.received] == ["car_navi"]
    fake_app.replies["car_navi"] = {"ok": True, "reason": ""}
    assert run(capsys, environ, "navigate", "箱根湯本駅", "--target", "car") == (
        0, "箱根湯本駅を車のナビに送ったよ。ナビの画面で開始を押してね。")


def test_both_navis_keep_their_own_destination(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """車のナビと Google マップで、別々の目的地を覚える。"""
    fake_app.replies["car_navi"] = {"ok": True, "reason": "", "places": [SHINSHIRO]}
    run(capsys, environ, "navigate", "道の駅もっくる新城")
    run(capsys, environ, "navigate", "コンビニ", "--target", "maps")
    trips = saved(environ)
    assert (trips.active, trips.maps.destination, trips.car.destination) == ("maps", "コンビニ", "道の駅もっくる新城")


def test_add_stop_resends_the_whole_car_route(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """車のナビでは、経由地を足した経路を座標で丸ごと送り直す。"""
    remember(environ, Trips(car=car_trip(Candidate("ENEOS 岡崎店", 34.95, 137.3, 1)), active="car"))
    code, speech = run(capsys, environ, "add-stop", "1")
    assert code == 0
    assert speech == ("ENEOS 岡崎店に寄ってから道の駅もっくる新城へ向かうよ。"
                      "車のナビの経路を入れ直したから、開始を押してね。")
    assert fake_app.received == [{
        "command": "car_navi",
        "destination": SHINSHIRO_PLACE.as_command(),
        "waypoints": [FUJIKAWA_PLACE.as_command(), {"name": "ENEOS 岡崎店", "latitude": 34.95, "longitude": 137.3}],
    }]
    assert saved(environ).car.waypoints == ("道の駅藤川宿", "ENEOS 岡崎店")


def test_add_stop_to_the_car_can_fail(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """送れなければ理由を読み上げ、経由地の上限を超えるなら送らない。"""
    candidate = Candidate("ENEOS 岡崎店", 34.95, 137.3, 1)
    remember(environ, Trips(car=car_trip(candidate), active="car"))
    fake_app.replies["car_navi"] = NOT_CONNECTED
    assert run(capsys, environ, "add-stop", "1") == (1, "車のナビに送れなかったよ。車のナビがつながっていません。")
    full = Trip("目的地", ("a", "b", "c", "d"), (candidate,), tuple(KnownPlace(name, 35, 137) for name in "abcde"))
    remember(environ, Trips(car=full, active="car"))
    assert run(capsys, environ, "add-stop", "1") == (1, "車のナビの経由地は4か所までだよ。")
    assert len(fake_app.received) == 1


def test_stop_and_overview_with_the_car(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """車のナビの案内は止められないと伝える。ルート全体は車のナビの座標で出す。"""
    remember(environ, Trips(Trip("コンビニ"), car_trip(), "car"))
    assert run(capsys, environ, "overview") == (0, "道の駅もっくる新城までのルート全体を出したよ。")
    assert fake_app.received[0] == {"command": "route_overview", "destination": "34.917943,137.533881",
                                    "waypoints": ["34.914399,137.217124"]}
    expected = "Googleマップのナビを終わったよ。車のナビの案内は、ナビの画面で終えてね。"
    assert run(capsys, environ, "stop") == (0, expected)
    assert saved(environ) == Trips(Trip(), car_trip(), "car")


def test_along_route_on_the_car_uses_coordinates(capsys: Capture, environ: Environ,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """車のナビの経路沿いを探すときは、場所を調べ直さずに座標で経路を引く。"""
    remember(environ, Trips(car=car_trip(), active="car"))
    resolved: list[str] = []

    def resolve(_services: route_search.Services, name: str) -> Point:
        """引いた地点を記録する。"""
        resolved.append(name)
        return Point(35.0, 137.0)

    monkeypatch.setattr(route_search, "current_location", lambda _services: Point(34.9, 137.0))
    monkeypatch.setattr(route_search, "resolve", resolve)
    route = Route((Point(34.9, 137.0), Point(35.0, 137.0)), (100.0,))
    monkeypatch.setattr(route_search, "fetch_route", lambda *_args: route)
    monkeypatch.setattr(route_search, "fetch_places", lambda *_args: [])
    assert run(capsys, environ, "along-route", "fuel")[0] == 0
    assert resolved == ["34.914399,137.217124", "34.917943,137.533881"]
    assert saved(environ).active == "car"
