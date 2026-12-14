"""ナビの目的地・経由地と、最後に読み上げたルート沿いの候補を、ナビごと（Google マップと車のナビ）に覚えておく。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

STATE_PATH_ENV = "ARGOS_ANDROID_STATE_PATH"
DEFAULT_STATE_PATH = "~/.local/state/argos/android-trip.json"

NaviKind = Literal["maps", "car"]


@dataclass(frozen=True)
class KnownPlace:
    """場所が決まった地点。車のナビへは、場所を調べ直さずに座標で送る。"""

    name: str
    lat: float
    lon: float

    def as_waypoint(self) -> str:
        """Google マップや経路の検索に渡す座標の文字列。"""
        return f"{self.lat:.6f},{self.lon:.6f}"

    def as_command(self) -> dict[str, str | float]:
        """アプリの car_navi に渡す地点。"""
        return {"name": self.name, "latitude": self.lat, "longitude": self.lon}


@dataclass(frozen=True)
class Candidate:
    """読み上げた候補。leg_index は、何番目の経由地の手前に入れるか。"""

    name: str
    lat: float
    lon: float
    leg_index: int

    def as_waypoint(self) -> str:
        """Google マップの経由地。名前だと別の店舗に解決されうるため座標にする。"""
        return f"{self.lat:.6f},{self.lon:.6f}"

    def as_place(self) -> KnownPlace:
        """場所が決まった地点にする。"""
        return KnownPlace(self.name, self.lat, self.lon)


@dataclass(frozen=True)
class Trip:
    """今のナビ。destination が空ならナビしていない。

    places は、車のナビへ送った地点（経由地の順、最後が目的地）。Google マップのナビでは空。
    """

    destination: str = ""
    waypoints: tuple[str, ...] = ()
    candidates: tuple[Candidate, ...] = field(default=())
    places: tuple[KnownPlace, ...] = ()

    def with_stop(self, candidate: Candidate) -> Trip:
        """候補をルート上の位置に合う順番で経由地に加え、候補は使い終わりにする。"""
        position = min(candidate.leg_index, len(self.waypoints))
        if self.places:
            waypoints = (*self.waypoints[:position], candidate.name, *self.waypoints[position:])
            places = (*self.places[:position], candidate.as_place(), *self.places[position:])
            return Trip(self.destination, waypoints, (), places)
        waypoints = (*self.waypoints[:position], candidate.as_waypoint(), *self.waypoints[position:])
        return Trip(self.destination, waypoints, ())

    def route_queries(self) -> tuple[str, list[str]]:
        """Google マップや経路の検索に渡す目的地と経由地。場所が決まっていれば座標を使う。"""
        if not self.places:
            return self.destination, list(self.waypoints)
        return self.places[-1].as_waypoint(), [place.as_waypoint() for place in self.places[:-1]]


@dataclass(frozen=True)
class Trips:
    """Google マップと車のナビ、それぞれのナビと、最後に使った方。"""

    maps: Trip = Trip()
    car: Trip = Trip()
    active: NaviKind = "maps"

    @property
    def current(self) -> Trip:
        """最後に使った方のナビ。"""
        return self.car if self.active == "car" else self.maps

    def updated(self, kind: NaviKind, trip: Trip) -> Trips:
        """片方のナビを置き換え、それを最後に使った方にする。"""
        return replace(self, **{kind: trip}, active=kind)

    def with_current(self, trip: Trip) -> Trips:
        """最後に使った方のナビを置き換える。"""
        return self.updated(self.active, trip)

    def without_maps(self) -> Trips:
        """Google マップのナビを忘れる。車のナビが残っていれば、それを最後に使った方にする。"""
        return Trips(Trip(), self.car, "car" if self.car.destination else "maps")


def state_path(environ: Mapping[str, str]) -> Path:
    """状態ファイルの場所。"""
    return Path(environ.get(STATE_PATH_ENV) or DEFAULT_STATE_PATH).expanduser()


def _trip_from(raw: Mapping[str, Any]) -> Trip:
    """保存した1つのナビを読む。JSON の中身は、ここで型のあるデータにする。"""
    return Trip(
        destination=str(raw.get("destination", "")),
        waypoints=tuple(str(item) for item in raw.get("waypoints", [])),
        candidates=tuple(Candidate(**item) for item in raw.get("candidates", [])),
        places=tuple(KnownPlace(**item) for item in raw.get("places", [])),
    )


def load(path: Path) -> Trips:
    """壊れている・ないときは、ナビしていない状態として扱う。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        active = raw.get("active", "maps")
        return Trips(_trip_from(raw.get("maps", {})), _trip_from(raw.get("car", {})),
                     "car" if active == "car" else "maps")
    except (OSError, ValueError, TypeError, AttributeError):
        return Trips()


def save(path: Path, trips: Trips) -> None:
    """途中で落ちても壊れたファイルを残さないよう、書いてから置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(trips), ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
