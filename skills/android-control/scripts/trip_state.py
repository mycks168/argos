"""ナビの目的地・経由地と、最後に読み上げたルート沿いの候補を覚えておく。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

STATE_PATH_ENV = "ARGOS_ANDROID_STATE_PATH"
DEFAULT_STATE_PATH = "~/.local/state/argos/android-trip.json"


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


@dataclass(frozen=True)
class Trip:
    """今のナビ。destination が空ならナビしていない。"""

    destination: str = ""
    waypoints: tuple[str, ...] = ()
    candidates: tuple[Candidate, ...] = field(default=())

    def with_stop(self, candidate: Candidate) -> Trip:
        """候補をルート上の位置に合う順番で経由地に加え、候補は使い終わりにする。"""
        position = min(candidate.leg_index, len(self.waypoints))
        waypoints = (*self.waypoints[:position], candidate.as_waypoint(), *self.waypoints[position:])
        return Trip(self.destination, waypoints, ())


def state_path(environ: Mapping[str, str]) -> Path:
    """状態ファイルの場所。"""
    return Path(environ.get(STATE_PATH_ENV) or DEFAULT_STATE_PATH).expanduser()


def load(path: Path) -> Trip:
    """壊れている・ないときは、ナビしていない状態として扱う。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return Trip(
            destination=str(raw.get("destination", "")),
            waypoints=tuple(str(item) for item in raw.get("waypoints", [])),
            candidates=tuple(Candidate(**item) for item in raw.get("candidates", [])),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return Trip()


def save(path: Path, trip: Trip) -> None:
    """途中で落ちても壊れたファイルを残さないよう、書いてから置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(trip), ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)
