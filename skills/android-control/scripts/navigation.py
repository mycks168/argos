"""ナビの開始・ルート全体の表示・終了・経由地の追加。

送り先は車のナビ（ナビ送りを通す）と Google マップの2つ。言われなければ車のナビに送り、
送れなければ Google マップで案内する。それぞれのナビを別々に覚えるため、両方で別の目的地を案内できる。
"""

from __future__ import annotations

import argparse
from typing import Literal

from app_client import CAR_NAVI_TIMEOUT_SECONDS, AppCommand, CommandResult
from skill_context import Context, Outcome
from trip_state import NaviKind, Trip

Target = Literal["auto", "car", "maps"]
TARGETS: tuple[Target, ...] = ("auto", "car", "maps")
# アプリ（とナビ送り）が1回に車のナビへ送れる地点の数（経由地と目的地を合わせて）。
CAR_MAX_POINTS = 5


def navigate(args: argparse.Namespace, context: Context) -> Outcome:
    """言われた送り先でナビを始め、目的地を覚える。"""
    trip = Trip(args.destination, tuple(args.waypoint or ()))
    target: Target = args.target
    if target == "maps":
        return _start_maps(context, trip, f"{trip.destination}へのナビを始めたよ。")
    car = _send_car(context, trip)
    if car.ok or target == "car":
        return _car_outcome(trip, car)
    fallback = f"車のナビに送れなかったから（{car.reason}）、Googleマップで{trip.destination}へのナビを始めたよ。"
    maps = _start_maps(context, trip, fallback)
    if maps.ok:
        return maps
    return Outcome(False, f"車のナビにもGoogleマップにも送れなかったよ。{car.reason}。{maps.speech}")


def _start_maps(context: Context, trip: Trip, success: str) -> Outcome:
    """Google マップで経由地つきのナビを始め、うまくいったら覚える。"""
    destination, waypoints = trip.route_queries()
    command = AppCommand("navigate", {"destination": destination, "waypoints": waypoints})
    outcome = context.send(command, success, "ナビを開始")
    if outcome.ok:
        _remember(context, "maps", Trip(trip.destination, trip.waypoints))
    return outcome


def _send_car(context: Context, trip: Trip) -> CommandResult:
    """車のナビへ送ってもらい、うまくいったら場所の決まった地点ごと覚える。"""
    result = context.request(_car_command(trip), CAR_NAVI_TIMEOUT_SECONDS)
    if result.ok:
        _remember(context, "car", Trip(trip.destination, trip.waypoints, (), result.places))
    return result


def _car_outcome(trip: Trip, result: CommandResult) -> Outcome:
    """車のナビへの送信の結果を、読み上げる文にする。"""
    if not result.ok:
        return Outcome(False, f"車のナビに送れなかったよ。{result.reason}。")
    sent = f"{trip.destination}{_spoken_address(result)}を車のナビに送ったよ。"
    return Outcome(True, f"{sent}ナビの画面で開始を押してね。")


def _car_command(trip: Trip) -> AppCommand:
    """場所が決まった地点は座標で、まだのものは名前で送る。"""
    if trip.places:
        *stops, destination = (place.as_command() for place in trip.places)
        return AppCommand("car_navi", {"destination": destination, "waypoints": stops})
    return AppCommand("car_navi", {"destination": trip.destination, "waypoints": list(trip.waypoints)})


def _spoken_address(result: CommandResult) -> str:
    """目的地の住所を、名前の後ろに添える形にする。住所が分からなければ添えない。"""
    address = result.addresses[-1] if result.addresses else ""
    return f"（{address}）" if address else ""


def _remember(context: Context, kind: NaviKind, trip: Trip) -> None:
    """片方のナビを覚え、それを最後に使った方にする。"""
    context.save_trips(context.load_trips().updated(kind, trip))


def overview(args: argparse.Namespace, context: Context) -> Outcome:
    """目的地が言われなければ、最後に使ったナビの目的地までのルート全体を Google マップに出す。"""
    trip = context.load_trip()
    destination = args.destination or trip.destination
    if not destination:
        return Outcome(False, "どこまでのルートか分からないよ。目的地を教えてね。")
    query, waypoints = trip.route_queries() if destination == trip.destination else (destination, [])
    command = AppCommand("route_overview", {"destination": query, "waypoints": waypoints})
    return context.send(command, f"{destination}までのルート全体を出したよ。", "ルートを表示")


def stop(_args: argparse.Namespace, context: Context) -> Outcome:
    """Google マップのナビを終え、その目的地を忘れる。車のナビの案内は止められない。"""
    trips = context.load_trips()
    success = "ナビを終わったよ。"
    if trips.active == "car":
        success = "Googleマップのナビを終わったよ。車のナビの案内は、ナビの画面で終えてね。"
    outcome = context.send(AppCommand("stop_navigation"), success, "ナビを終了")
    if outcome.ok:
        context.save_trips(trips.without_maps())
    return outcome


def add_stop(args: argparse.Namespace, context: Context) -> Outcome:
    """読み上げた候補の1つを、最後に使ったナビの経由地にして、経路を入れ直す。"""
    trips = context.load_trips()
    trip = trips.current
    if not 1 <= args.number <= len(trip.candidates):
        return Outcome(False, "その番号の候補がないよ。もう一度ルート沿いを探してね。")
    candidate = trip.candidates[args.number - 1]
    updated = trip.with_stop(candidate)
    success = f"{candidate.name}に寄ってから{trip.destination}へ向かうよ。"
    if trips.active == "maps":
        return _start_maps(context, updated, success)
    if len(updated.places) > CAR_MAX_POINTS:
        return Outcome(False, f"車のナビの経由地は{CAR_MAX_POINTS - 1}か所までだよ。")
    result = context.request(_car_command(updated), CAR_NAVI_TIMEOUT_SECONDS)
    if not result.ok:
        return _car_outcome(updated, result)
    _remember(context, "car", updated)
    return Outcome(True, f"{success}車のナビの経路を入れ直したから、開始を押してね。")
