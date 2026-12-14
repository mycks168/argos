"""コマンドごとの指示・読み上げ・ナビの状態を検証する。"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import android_control
import pytest
import route_search
import trip_state
from conftest import FakeApp
from route_geometry import Place, Point, Route
from trip_state import Candidate, Trip, Trips

ORIGIN = Point(35.0, 139.0)
Capture = pytest.CaptureFixture[str]
Environ = dict[str, str]


def run(capsys: Capture, environ: Environ, *argv: str) -> tuple[int, str]:
    """コマンドを実行し、終了コードと読み上げる文を返す。"""
    code = android_control.main(list(argv), environ)
    return code, capsys.readouterr().out.strip().splitlines()[-1]


def test_settings_come_from_the_shared_config(monkeypatch: pytest.MonkeyPatch, capsys: Capture,
                                             fake_app: FakeApp, environ: Environ) -> None:
    """環境を渡されなければ、ARGOS 共通の設定（config.yaml と環境変数）で操作する。"""
    monkeypatch.setattr(android_control, "project_environment", lambda: environ)
    assert android_control.main(["map"]) == 0
    assert fake_app.received == [{"command": "show_map"}]
    capsys.readouterr()


def test_unreadable_config_is_reported_without_operating(monkeypatch: pytest.MonkeyPatch, capsys: Capture,
                                                        fake_app: FakeApp) -> None:
    """設定ファイルを読めなければ、操作せずにその旨を読み上げる文にする。"""
    def broken() -> Environ:
        """設定ファイルを読めない場合。"""
        raise ValueError("/opt/argos/config.yaml: 読めません")

    monkeypatch.setattr(android_control, "project_environment", broken)
    assert android_control.main(["map"]) == 1
    assert "config.yaml" in capsys.readouterr().out
    assert not fake_app.received


def saved(environ: dict[str, str]) -> Trips:
    """保存されたナビの状態。"""
    return trip_state.load(Path(environ["ARGOS_ANDROID_STATE_PATH"]))


def remember(environ: dict[str, str], trips: Trips) -> None:
    """ナビの状態を用意する。"""
    trip_state.save(Path(environ["ARGOS_ANDROID_STATE_PATH"]), trips)


class SimpleCase(NamedTuple):
    """引数・送る指示・読み上げる文の組。"""

    argv: list[str]
    command: dict[str, str]
    speech: str


SIMPLE_CASES = [
    SimpleCase(["place", "箱根湯本駅"], {"command": "show_place", "query": "箱根湯本駅"},
               "箱根湯本駅を地図に出したよ。"),
    SimpleCase(["dashboard"], {"command": "show_dashboard"}, "ダッシュボードを出したよ。"),
    SimpleCase(["map"], {"command": "show_map"}, "地図に戻したよ。"),
    SimpleCase(["spotify", "spotify:playlist:1"], {"command": "open_spotify", "uri": "spotify:playlist:1"},
               "Spotifyで開いたよ。"),
    SimpleCase(["media", "next"], {"command": "media", "action": "next"}, "次の曲にしたよ。"),
]


@pytest.mark.parametrize("case", SIMPLE_CASES)
def test_simple_commands(capsys: Capture, environ: Environ, fake_app: FakeApp, case: SimpleCase) -> None:
    """そのまま指示を送り、決まった文を読み上げる。"""
    assert run(capsys, environ, *case.argv) == (0, case.speech)
    assert fake_app.received == [case.command]


def test_navigate_overview_and_stop_track_destination(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """マップのナビで目的地を覚え、ルート全体の表示に使い、ナビの終了で忘れる。"""
    assert run(capsys, environ, "navigate", "箱根湯本駅", "--waypoint", "小田原駅", "--target", "maps")[0] == 0
    assert saved(environ) == Trips(Trip("箱根湯本駅", ("小田原駅",)))
    assert run(capsys, environ, "overview") == (0, "箱根湯本駅までのルート全体を出したよ。")
    assert run(capsys, environ, "overview", "熱海駅")[0] == 0
    assert run(capsys, environ, "stop") == (0, "ナビを終わったよ。")
    assert saved(environ) == Trips()
    assert fake_app.received == [
        {"command": "navigate", "destination": "箱根湯本駅", "waypoints": ["小田原駅"]},
        {"command": "route_overview", "destination": "箱根湯本駅", "waypoints": ["小田原駅"]},
        {"command": "route_overview", "destination": "熱海駅", "waypoints": []},
        {"command": "stop_navigation"},
    ]


def test_refusal_is_spoken_and_keeps_state(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """アプリができなかったときは理由を読み上げ、終了コード 1 で状態を変えない。"""
    fake_app.reply = {"ok": False, "reason": "Google マップがありません"}
    code, speech = run(capsys, environ, "navigate", "箱根湯本駅", "--target", "maps")
    assert code == 1
    assert speech == "ナビを開始できなかったよ。Google マップがありません"
    assert saved(environ) == Trips()
    assert run(capsys, environ, "stop")[0] == 1


def test_overview_without_destination(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """目的地が分からなければ、指示を送らずに聞き返す。"""
    assert run(capsys, environ, "overview")[0] == 1
    assert fake_app.received == []


def test_missing_configuration_is_spoken(capsys: Capture, tmp_path: Path) -> None:
    """設定が足りないときは、その旨を読み上げる。"""
    code, speech = run(capsys, {"ARGOS_ANDROID_STATE_PATH": str(tmp_path / "trip.json")}, "map")
    assert code == 1
    assert "ARGOS_ANDROID_URL" in speech


def fake_search(monkeypatch: pytest.MonkeyPatch, places: list[Place]) -> list[list[Point]]:
    """北へ約 2.2km の直線ルートと、決めておいた施設を返すようにする。経路を引いた地点を返す。"""
    points = tuple(Point(ORIGIN.lat + step * 0.001, ORIGIN.lon) for step in range(21))
    routed: list[list[Point]] = []

    def fetch_route(_services: route_search.Services, stops: list[Point]) -> Route:
        """経路を引いた地点を記録する。"""
        routed.append(stops)
        return Route(points, (1100.0, 2200.0))

    monkeypatch.setattr(route_search, "current_location", lambda _services: ORIGIN)
    monkeypatch.setattr(route_search, "resolve", lambda _services, _name: Point(35.02, 139.0))
    monkeypatch.setattr(route_search, "fetch_route", fetch_route)
    monkeypatch.setattr(route_search, "fetch_places", lambda *_args: places)
    return routed


def test_along_route_then_add_stop(capsys: Capture, environ: Environ, fake_app: FakeApp,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """ルート沿いの候補を読み上げて覚え、選んだ番号を経由地にしてナビし直す。"""
    remember(environ, Trips(Trip("箱根湯本駅", ("小田原駅",))))
    routed = fake_search(monkeypatch, [
        Place("出光 箱根店", Point(35.015, 139.0)),
        Place("ENEOS 湯本店", Point(35.005, 139.0)),
    ])
    code, speech = run(capsys, environ, "along-route", "fuel")
    assert code == 0
    assert speech == ("ルート沿いのガソリンスタンドは、1番 ENEOS 湯本店（600メートル先）、"
                      "2番 出光 箱根店（1.7キロ先）。寄るなら番号で教えてね。")
    assert len(routed[0]) == 3
    assert saved(environ).maps.candidates[0] == Candidate("ENEOS 湯本店", 35.005, 139.0, 0)
    code, speech = run(capsys, environ, "add-stop", "2")
    assert (code, speech) == (0, "出光 箱根店に寄ってから箱根湯本駅へ向かうよ。")
    assert fake_app.received[-1] == {"command": "navigate", "destination": "箱根湯本駅",
                                     "waypoints": ["小田原駅", "35.015000,139.000000"]}
    assert saved(environ).maps.candidates == ()


def test_along_route_without_results_or_destination(capsys: Capture, environ: Environ,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """ナビしていなければ探さない。見つからなければその旨を読み上げる。"""
    assert run(capsys, environ, "along-route", "fuel")[0] == 1
    remember(environ, Trips(Trip("箱根湯本駅")))
    fake_search(monkeypatch, [])
    expected = (0, "ルート沿い500メートル以内にトイレは見つからなかったよ。")
    assert run(capsys, environ, "along-route", "toilets") == expected


def test_add_stop_with_unknown_number(capsys: Capture, environ: Environ, fake_app: FakeApp) -> None:
    """読み上げていない番号は選べない。"""
    assert run(capsys, environ, "add-stop", "1")[0] == 1
    assert fake_app.received == []


def test_search_failure_is_spoken(capsys: Capture, environ: Environ, monkeypatch: pytest.MonkeyPatch) -> None:
    """検索に失敗したら、その理由を読み上げる。"""
    remember(environ, Trips(Trip("箱根湯本駅")))

    def unavailable(_services: route_search.Services) -> Point:
        """現在地が取れない。"""
        raise route_search.SearchError("今の場所が分からないよ")

    monkeypatch.setattr(route_search, "current_location", unavailable)
    assert run(capsys, environ, "along-route", "fuel") == (1, "今の場所が分からないよ")


@pytest.mark.parametrize(("distance_m", "spoken"), [(30, "100メートル"), (640, "600メートル"), (1250, "1.2キロ")])
def test_spoken_distance(distance_m: float, spoken: str) -> None:
    """近いときはメートル、遠いときはキロで読む。"""
    assert android_control.spoken_distance(distance_m) == spoken
