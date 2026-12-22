#!/usr/bin/env python3
"""名前で場所を検索し、ARGOSダッシュボードにプロットするスクリプト。"""

import argparse
import csv
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from argos.yaml_config import project_environment

# 同一ディレクトリの send_overlay をインポートするため sys.path を調整
sys.path.append(str(Path(__file__).parent))
import send_overlay

OVERPASS_URL = "https://overpass.kumi.systems/api/interpreter"
DATA_DIR = Path(__file__).parent.parent / "data"


# 見つかった場所（緯度, 経度, 名前）。
Candidate = tuple[float, float, str]
# 東北の道の駅（休憩所）だけを探す Overpass の問い合わせ。
OVERPASS_QUERY = '[out:json][timeout:20];(nwr["highway"="rest_area"](38.8,139.5,40.8,142.8););out center;'
OVERPASS_TIMEOUT_SECONDS = 25.0
DEFAULT_ZOOM = 13


def _normalize_query(query_str: str) -> str:
    """「道の駅」を外し、大文字小文字をそろえた検索語にする。"""
    return query_str.replace("道の駅", "").strip().lower()


def _matches(name: str, norm_query: str) -> bool:
    """名前と検索語のどちらかがもう一方を含めば一致とみなす。"""
    return norm_query in name.lower() or name.lower() in norm_query


def _nearest(candidates: list[Candidate], cur_lat: float | None, cur_lng: float | None) -> Candidate | None:
    """候補がなければ None。現在地が分かれば最も近いもの、分からなければ最初のものを返す。"""
    if not candidates:
        return None
    if cur_lat is not None and cur_lng is not None:
        candidates = sorted(candidates, key=lambda c: (c[0] - cur_lat) ** 2 + (c[1] - cur_lng) ** 2)
    return candidates[0]


def _row_candidate(row: dict[str, str], norm_query: str) -> Candidate | None:
    """CSVの1行が検索語に合い、座標が読めれば候補にする。"""
    name = row.get("name", "")
    lat_str = row.get("latitude", "")
    lng_str = row.get("longitude", "")
    if not name or not lat_str or not lng_str or not _matches(name, norm_query):
        return None
    try:
        return float(lat_str), float(lng_str), f"道の駅 {name}"
    except ValueError:
        return None


def _csv_candidates(csv_path: Path, norm_query: str) -> list[Candidate]:
    """1つのCSVから候補を集める。読めないファイルは警告を出して飛ばす。"""
    try:
        with open(csv_path, mode="r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except Exception as e:
        print(f"Warning: CSVファイルの読み込み中にエラーが発生しました ({csv_path.name}): {e}")
        return []
    return [candidate for candidate in (_row_candidate(row, norm_query) for row in rows) if candidate]


def search_local_csv(query_str: str, cur_lat: float | None = None, cur_lng: float | None = None) -> Candidate | None:
    """ローカルのすべての道の駅CSVファイルから場所を検索します。"""
    if not DATA_DIR.exists() or not DATA_DIR.is_dir():
        return None
    norm_query = _normalize_query(query_str)
    # rawデータは除外
    csv_paths = [p for p in DATA_DIR.glob("*.csv") if not p.name.endswith("_raw.csv")]
    candidates = [candidate for path in csv_paths for candidate in _csv_candidates(path, norm_query)]
    return _nearest(candidates, cur_lat, cur_lng)


def _element_candidate(element: dict, norm_query: str) -> Candidate | None:
    """Overpass の1件が検索語に合い、座標があれば候補にする。"""
    tags = element.get("tags", {})
    name = tags.get("name") or tags.get("brand") or tags.get("operator") or ""
    if not _matches(name, norm_query):
        return None
    lat = element.get("lat") or element.get("center", {}).get("lat")
    lng = element.get("lon") or element.get("center", {}).get("lon")
    if lat is None or lng is None:
        return None
    return lat, lng, name


def _search_overpass(query_str: str, cur_lat: float | None, cur_lng: float | None) -> Candidate | None:
    """Overpass API (kumi.systems ミラー) で東北の道の駅を探す。"""
    url = f"{OVERPASS_URL}?data={urllib.parse.quote(OVERPASS_QUERY, safe='')}"
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "curl/7.81.0")
    req.add_header("Accept", "*/*")
    with urllib.request.urlopen(req, timeout=OVERPASS_TIMEOUT_SECONDS) as res:
        data = json.loads(res.read().decode("utf-8"))
    norm_query = _normalize_query(query_str)
    elements = data.get("elements", [])
    candidates = [candidate for candidate in (_element_candidate(el, norm_query) for el in elements) if candidate]
    return _nearest(candidates, cur_lat, cur_lng)


def search_location(query_str: str, cur_lat: float | None = None, cur_lng: float | None = None) -> Candidate | None:
    """ローカルCSVを優先して検索し、なければOverpass APIをフォールバックとして使用します。"""
    # まずローカルの道の駅CSVから検索（高速かつオフラインで動作）
    local_result = search_local_csv(query_str, cur_lat, cur_lng)
    if local_result:
        return local_result
    print("ローカルデータに見つからないため、オンライン検索を試みます...")
    return _search_overpass(query_str, cur_lat, cur_lng)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """コマンドライン引数を読む。"""
    parser = argparse.ArgumentParser(description="名前で場所を検索し、ARGOSダッシュボードにプロットします。")
    parser.add_argument("-q", "--query", action="append", required=True,
                        help="検索する場所の名前（複数指定可能、例：-q '道の駅 にしね' -q '道の駅 三田貝分校'）")
    parser.add_argument("--target-slot", choices=["center", "right"], default="center",
                        help="対象スロット（center または right、デフォルトは center）")
    parser.add_argument("--color", default="orange", help="マーカーの色（デフォルト：orange）")
    parser.add_argument("--zoom", type=int, default=DEFAULT_ZOOM, help="ズームレベル（デフォルト：13）")
    parser.add_argument("--current-location", action="store_true", help="現在地も一緒に表示する")
    parser.add_argument("--route", action="store_true", help="目的地間（および現在地）の道路沿いのルートを描画する")
    parser.add_argument("--dry-run", action="store_true", help="送信せずにプロット用の引数と検索結果を表示する")
    return parser.parse_args(argv)


def _current_location() -> tuple[float | None, float | None]:
    """ダッシュボードから現在地を取る。取れなければ警告を出して (None, None) を返す。"""
    connection = send_overlay.DashboardConnection.from_environment(project_environment())
    try:
        return send_overlay.fetch_current_location(connection)
    except Exception as e:
        print(f"Warning: 現在地の取得に失敗しました: {e}")
        return None, None


def _find_all(queries: list[str], cur_lat: float | None, cur_lng: float | None) -> list[Candidate] | None:
    """検索語ごとに場所を探す。1つでも見つからない・失敗したら None を返す。"""
    found = []
    for q in queries:
        print(f"検索中: '{q}' ...")
        try:
            result = search_location(q, cur_lat, cur_lng)
        except Exception as e:
            print(f"Error: 検索中にエラーが発生しました ({q}): {e}")
            return None
        if not result:
            print(f"Error: '{q}' が見つかりませんでした。")
            return None
        lat, lng, name = result
        print(f"見つかりました: {name} (緯度: {lat}, 経度: {lng})")
        found.append(result)
    return found


def _map_title(names: list[str]) -> str:
    """1か所ならその名前、複数なら「〜 ほか N箇所」にする。"""
    return names[0] if len(names) == 1 else f"{names[0]} ほか {len(names)}箇所"


def _send_overlay_args(args: argparse.Namespace, found: list[Candidate]) -> list[str]:
    """見つかった場所を地図に出すための send_overlay.py の引数を作る。"""
    send_args = [
        "--type", "map",
        "--target-slot", args.target_slot,
        "--title", _map_title([name for _lat, _lng, name in found]),
        "--zoom", str(args.zoom),
        "--label-mode", "popup",
    ]
    for lat, lng, name in found:
        send_args.extend(["--point", f"{lat},{lng},{name},{args.color}"])
    if args.current_location:
        send_args.append("--current-location")
    if args.route:
        send_args.append("--route")
    if args.dry_run:
        send_args.append("--dry-run")
    return send_args


def main(argv: list[str] | None = None) -> int:
    """CLIエントリポイント。"""
    args = _parse_args(argv)
    cur_lat, cur_lng = _current_location() if args.current_location else (None, None)
    found = _find_all(args.query, cur_lat, cur_lng)
    if found is None:
        return 1
    send_args = _send_overlay_args(args, found)
    if args.dry_run:
        print(f"send_overlay 実行引数: {send_args}")
    return send_overlay.main(send_args)


if __name__ == "__main__":
    sys.exit(main())
