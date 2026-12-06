"""車のスマホ（argos-android）で Google マップ・Spotify・メディアを操作し、ルート沿いの施設を探す。

標準出力の最後の行が読み上げる文。できなかったときは終了コード 1 で、理由も標準エラーに出す。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import app_client
import route_geometry
import route_search
import trip_state
from app_client import AppCommand, EndpointError
from route_search import SearchError
from trip_state import Trip

from argos.yaml_config import project_environment

SEARCH_RADIUS_M = 500
SEARCH_LIMIT = 3
# 検索半径と同じ間隔で間引けば、折れ線の点の間に探し漏れの隙間ができない。
SAMPLE_INTERVAL_M = 500.0
# 遠くの候補は寄り道に向かないうえ、検索の要求が長くなるため、先の 50km までにする。
SEARCH_AHEAD_M = 50_000.0
METERS_PER_KM = 1000
ROUND_METERS = 100

MEDIA_REPLIES = {
    "play": "再生したよ。",
    "pause": "止めたよ。",
    "play_pause": "再生と一時停止を切り替えたよ。",
    "next": "次の曲にしたよ。",
    "previous": "前の曲にしたよ。",
}


@dataclass(frozen=True)
class Outcome:
    """操作の結果と、読み上げる文。"""

    ok: bool
    speech: str


@dataclass(frozen=True)
class Context:
    """実行時の設定の読み口。"""

    environ: Mapping[str, str]

    @property
    def state_path(self) -> Path:
        """ナビの状態のファイル。"""
        return trip_state.state_path(self.environ)

    def load_trip(self) -> Trip:
        """今のナビ。"""
        return trip_state.load(self.state_path)

    def save_trip(self, trip: Trip) -> None:
        """ナビの状態を残す。"""
        trip_state.save(self.state_path, trip)

    def send(self, command: AppCommand, success: str, action: str) -> Outcome:
        """アプリへ指示を送り、できなかったときは理由を添える。"""
        result = app_client.send(app_client.load_endpoint(self.environ), command)
        if result.ok:
            return Outcome(True, success)
        return Outcome(False, f"{action}できなかったよ。{result.reason}")


def navigate(args: argparse.Namespace, context: Context) -> Outcome:
    """ナビを始め、目的地を覚える。"""
    trip = Trip(args.destination, tuple(args.waypoint or ()))
    return _start(context, trip, f"{args.destination}へのナビを始めたよ。")


def _start(context: Context, trip: Trip, success: str) -> Outcome:
    """経由地つきでナビを始め、うまくいったら状態を残す。"""
    command = AppCommand("navigate", {"destination": trip.destination, "waypoints": list(trip.waypoints)})
    outcome = context.send(command, success, "ナビを開始")
    if outcome.ok:
        context.save_trip(trip)
    return outcome


def show_place(args: argparse.Namespace, context: Context) -> Outcome:
    """場所を地図に出す。"""
    command = AppCommand("show_place", {"query": args.query})
    return context.send(command, f"{args.query}を地図に出したよ。", "地図に表示")


def overview(args: argparse.Namespace, context: Context) -> Outcome:
    """目的地が言われなければ、ナビ中の目的地までのルート全体を出す。"""
    trip = context.load_trip()
    destination = args.destination or trip.destination
    if not destination:
        return Outcome(False, "どこまでのルートか分からないよ。目的地を教えてね。")
    waypoints = list(trip.waypoints) if destination == trip.destination else []
    command = AppCommand("route_overview", {"destination": destination, "waypoints": waypoints})
    return context.send(command, f"{destination}までのルート全体を出したよ。", "ルートを表示")


def stop(_args: argparse.Namespace, context: Context) -> Outcome:
    """ナビを終え、目的地を忘れる。"""
    outcome = context.send(AppCommand("stop_navigation"), "ナビを終わったよ。", "ナビを終了")
    if outcome.ok:
        context.save_trip(Trip())
    return outcome


def dashboard(_args: argparse.Namespace, context: Context) -> Outcome:
    """ダッシュボードを前面に出す。ナビは続く。"""
    return context.send(AppCommand("show_dashboard"), "ダッシュボードを出したよ。", "ダッシュボードを表示")


def show_map(_args: argparse.Namespace, context: Context) -> Outcome:
    """Google マップを前面に戻す。"""
    return context.send(AppCommand("show_map"), "地図に戻したよ。", "地図に切り替え")


def spotify(args: argparse.Namespace, context: Context) -> Outcome:
    """Spotify の URI を開く。"""
    return context.send(AppCommand("open_spotify", {"uri": args.uri}), "Spotifyで開いたよ。", "Spotifyで開く")


def media(args: argparse.Namespace, context: Context) -> Outcome:
    """再生中のアプリを操作する。"""
    return context.send(AppCommand("media", {"action": args.action}), MEDIA_REPLIES[args.action], "再生の操作")


def along_route(args: argparse.Namespace, context: Context) -> Outcome:
    """ナビ中のルート沿いの施設を近い順に読み上げ、番号で選べるよう覚えておく。"""
    trip = context.load_trip()
    if not trip.destination:
        return Outcome(False, "ナビ中の目的地がないから、ルート沿いを探せないよ。")
    category = route_search.CATEGORIES[args.category]
    found = search_along(route_search.Services.from_environment(context.environ), trip, category)
    candidates = tuple(trip_state.Candidate(item.place.name, item.place.point.lat, item.place.point.lon,
                                            item.leg_index) for item in found)
    context.save_trip(Trip(trip.destination, trip.waypoints, candidates))
    return Outcome(True, describe_candidates(category.label, found))


def search_along(services: route_search.Services, trip: Trip,
                 category: route_search.Category) -> list[route_geometry.RoutePlace]:
    """現在地から経由地・目的地までの道路沿いで、先にある施設を探す。"""
    stops = [route_search.current_location(services)]
    stops += [route_search.resolve(services, name) for name in (*trip.waypoints, trip.destination)]
    route = route_search.fetch_route(services, stops)
    polyline = route_geometry.sample_ahead(route, SAMPLE_INTERVAL_M, SEARCH_AHEAD_M)
    places = route_search.fetch_places(services, category, polyline, SEARCH_RADIUS_M)
    return route_geometry.nearest_ahead(route, places, SEARCH_RADIUS_M, SEARCH_LIMIT)


def describe_candidates(label: str, found: list[route_geometry.RoutePlace]) -> str:
    """候補を番号つきで1文にする。"""
    if not found:
        return f"ルート沿い{SEARCH_RADIUS_M}メートル以内に{label}は見つからなかったよ。"
    items = "、".join(f"{number}番 {item.place.name}（{spoken_distance(item.ahead_m)}先）"
                     for number, item in enumerate(found, start=1))
    return f"ルート沿いの{label}は、{items}。寄るなら番号で教えてね。"


def spoken_distance(distance_m: float) -> str:
    """1km 未満は100m単位、それ以上は0.1km単位で読む。"""
    if distance_m < METERS_PER_KM:
        return f"{max(ROUND_METERS, round(distance_m / ROUND_METERS) * ROUND_METERS)}メートル"
    return f"{distance_m / METERS_PER_KM:.1f}キロ"


def add_stop(args: argparse.Namespace, context: Context) -> Outcome:
    """読み上げた候補の1つを経由地にして、ナビを始め直す。"""
    trip = context.load_trip()
    if not 1 <= args.number <= len(trip.candidates):
        return Outcome(False, "その番号の候補がないよ。もう一度ルート沿いを探してね。")
    candidate = trip.candidates[args.number - 1]
    return _start(context, trip.with_stop(candidate), f"{candidate.name}に寄ってから{trip.destination}へ向かうよ。")


def build_parser() -> argparse.ArgumentParser:
    """サブコマンドごとに、実行する関数を handler に持たせる。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="name", required=True)

    def add(name: str, handler: Callable[[argparse.Namespace, Context], Outcome],
            help_text: str) -> argparse.ArgumentParser:
        """サブコマンドを1つ加える。"""
        sub = commands.add_parser(name, help=help_text)
        sub.set_defaults(handler=handler)
        return sub

    navigation = add("navigate", navigate, "ナビを始める")
    navigation.add_argument("destination")
    navigation.add_argument("--waypoint", action="append", help="経由地（順に複数）")
    add("place", show_place, "場所を地図に出す").add_argument("query")
    add("overview", overview, "ルート全体を出す").add_argument("destination", nargs="?", default="")
    add("stop", stop, "ナビを終える")
    add("dashboard", dashboard, "ダッシュボードを前面に出す")
    add("map", show_map, "地図を前面に戻す")
    add("spotify", spotify, "Spotify の URI を開く").add_argument("uri")
    add("media", media, "再生の操作").add_argument("action", choices=sorted(MEDIA_REPLIES))
    add("along-route", along_route, "ルート沿いの施設を探す").add_argument(
        "category", choices=sorted(route_search.CATEGORIES))
    add("add-stop", add_stop, "候補を経由地にする").add_argument("number", type=int)
    return parser


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """操作して、読み上げる文を出す。"""
    args = build_parser().parse_args(argv)
    try:
        outcome = args.handler(args, Context(project_environment() if environ is None else environ))
    except (EndpointError, SearchError, ValueError) as failure:
        outcome = Outcome(False, str(failure))
    print(outcome.speech)
    if not outcome.ok:
        print(outcome.speech, file=sys.stderr)
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    sys.exit(main())
