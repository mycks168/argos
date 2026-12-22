#!/usr/bin/env python3
"""ARGOSダッシュボードにオーバーレイ表示を送信するスクリプト。"""

import argparse
import json
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from argos.yaml_config import project_environment

MAP_PRESETS = {
    "tsuruoka-roadstations": {
        "title": "鶴岡方面 道の駅",
        "target_slot": "right",
        "zoom": 10,
        "zoom_offset": 1,
        "label_mode": "popup",
        "points": [
            "38.2174734,140.0976128,白鷹ヤナ公園",
            "38.32733,140.16911,あさひまち",
            "38.3819,140.2027,おおえ",
            "38.398948,140.271135,寒河江",
            "38.43608,140.09922,にしかわ",
            "38.586999,139.874491,月山",
            "38.7820288,139.8469164,庄内みかわ",
            "38.7625,139.9975,しょうない",
        ],
    },
}


DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = "8765"
LOCATION_TIMEOUT_SECONDS = 3
SEND_TIMEOUT_SECONDS = 10
DEFAULT_ZOOM = 13
# 1地点の地図で場所を指定しなかったときの中心（東京）。
DEFAULT_LAT = 35.6895
DEFAULT_LNG = 139.6917
# 地図URLのクエリ名と、画面側へ渡す設定名が違うもの。
MAP_OPTION_NAMES = {"follow": "follow_current"}

Payload = dict[str, object]


@dataclass(frozen=True)
class DashboardConnection:
    """ARGOSダッシュボードAPIの接続先と認証トークン。"""

    host: str
    port: str
    token: str

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "DashboardConnection":
        """ARGOSと同じ設定（config.yamlと環境変数）から決める。"""
        return cls(
            host=environ.get("ARGOS_DASHBOARD_HOST") or DEFAULT_DASHBOARD_HOST,
            port=str(environ.get("ARGOS_DASHBOARD_PORT") or DEFAULT_DASHBOARD_PORT),
            token=environ.get("ARGOS_DASHBOARD_TOKEN") or "",
        )


def fetch_current_location(connection: DashboardConnection) -> tuple[float, float]:
    """ARGOSダッシュボードAPIから現在地を取得する。

    閲覧キーを設定したダッシュボードはトークンがないと現在地を返さないため、トークンを付けて問い合わせる。
    """
    url = f"http://{connection.host}:{connection.port}/api/location"
    request = urllib.request.Request(url)
    if connection.token:
        request.add_header("Authorization", f"Bearer {connection.token}")
    with urllib.request.urlopen(request, timeout=LOCATION_TIMEOUT_SECONDS) as res:
        payload = json.loads(res.read().decode("utf-8"))
    if not payload.get("available"):
        raise RuntimeError(f"現在地を取得できません: {payload}")
    return float(payload["lat"]), float(payload["lng"])


def apply_preset(args: argparse.Namespace) -> None:
    """地図プリセットをCLI引数へ反映する。"""
    if not args.preset:
        return
    preset = MAP_PRESETS[args.preset]
    args.type = "map"
    args.target_slot = args.target_slot or preset["target_slot"]
    args.title = args.title or preset["title"]
    args.zoom = args.zoom if args.zoom != DEFAULT_ZOOM else preset["zoom"]
    args.zoom_offset = args.zoom_offset or preset["zoom_offset"]
    args.label_mode = args.label_mode if args.label_mode != "permanent" else preset["label_mode"]
    if not args.point:
        args.point = list(preset["points"])


def build_payload(args: argparse.Namespace) -> Payload:
    """CLI引数からARGOSダッシュボードイベントpayloadを組み立てる。"""
    if args.type == "clear":
        return _clear_payload(args)
    if args.type == "swap":
        return {"type": "swap_slots"}
    payload: Payload = {
        "type": "overlay",
        "overlay_type": args.type,
        "title": args.title or "表示",
        "target_slot": args.target_slot,
    }
    payload.update(OVERLAY_BUILDERS[args.type](args))
    return payload


def _clear_payload(args: argparse.Namespace) -> Payload:
    """表示を消すイベントを作る。all は中央と右の、重なった表示をすべて消す（「全部消して」）。"""
    payload: Payload = {"type": "clear_overlay", "target_slot": args.target_slot}
    if args.target_slot == "all":
        payload["all_layers"] = True
    return payload


def _quote(value: object) -> str:
    """URLのクエリに入れる値を、区切り文字も含めてエスケープする。"""
    return urllib.parse.quote(str(value), safe="")


def _map_fields(args: argparse.Namespace) -> Payload:
    """地図の表示URLと、画面側へ渡す地図の設定を作る。"""
    query: list[tuple[str, str]] = [("zoom", str(args.zoom)), ("title", _quote(args.title or "目的地"))]
    options: Payload = {"zoom": args.zoom}
    for name, value in (*_map_view_params(args), *_map_target_params(args), *_map_extra_params(args)):
        query.append((name, _query_value(value)))
        options[MAP_OPTION_NAMES.get(name, name)] = value
    url = "/static/map.html?" + "&".join(f"{name}={value}" for name, value in query)
    return {"url": url, "options": options}


def _query_value(value: object) -> str:
    """値をURLのクエリの書き方にする。文字列はエスケープし、目的地の一覧は | でつなぎ、真偽値は 1 で表す。"""
    if isinstance(value, list):
        return _quote("|".join(value))
    if isinstance(value, str):
        return _quote(value)
    return "1" if value is True else str(value)


def _map_view_params(args: argparse.Namespace) -> list[tuple[str, object]]:
    """追加ズームとラベルの出し方のうち、既定から変えたものを返す。"""
    params: list[tuple[str, object]] = []
    if args.zoom_offset:
        params.append(("zoom_offset", args.zoom_offset))
    if args.label_mode != "permanent":
        params.append(("label_mode", args.label_mode))
    return params


def _map_target_params(args: argparse.Namespace) -> list[tuple[str, object]]:
    """複数の目的地、または1地点（未指定なら東京）とその色を返す。"""
    if args.point:
        return [("points", args.point)]
    params: list[tuple[str, object]] = [("lat", args.lat or DEFAULT_LAT), ("lng", args.lng or DEFAULT_LNG)]
    if args.color:
        params.append(("color", args.color))
    return params


def _map_extra_params(args: argparse.Namespace) -> list[tuple[str, object]]:
    """現在地・追従・道路沿いのルートの指定を返す。"""
    params: list[tuple[str, object]] = []
    if args.cur_lat is not None and args.cur_lng is not None:
        params += [("cur_lat", args.cur_lat), ("cur_lng", args.cur_lng)]
    if args.follow_current:
        params.append(("follow", True))
    if getattr(args, "osrm_url", None):
        params.append(("osrm_url", args.osrm_url))
    if getattr(args, "route", False):
        params.append(("route", True))
    return params


def _nav_fields(args: argparse.Namespace) -> Payload:
    """ナビ地図の表示URLと設定を作る。ナビは一番上の表示を置き換える。"""
    orientation = args.orientation if args.orientation in {"north", "heading"} else "north"
    url = (f"/static/nav.html?zoom={args.zoom}&title={_quote(args.title or 'ナビ')}"
           f"&orientation={orientation}&interval={args.interval_ms}")
    return {
        "url": url,
        "replace_top": True,
        "options": {"zoom": args.zoom, "orientation": orientation, "interval_ms": args.interval_ms},
    }


def _markdown_fields(args: argparse.Namespace) -> Payload:
    """Markdownの本文（ファイル指定があればその中身）と表示ページを返す。"""
    content = args.content or ""
    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            raise FileNotFoundError(f"ファイルが見つかりません: {args.file}")
        content = file_path.read_text(encoding="utf-8")
    return {"content": content, "url": args.url or "/static/reader.html"}


def _image_fields(args: argparse.Namespace) -> Payload:
    """画像を表示するビューアのURLを返す。"""
    if not args.url:
        raise ValueError("--type image の場合は --url (画像パス) が必須です。")
    return {"url": f"/static/viewer.html?url={_quote(args.url)}"}


def _html_fields(args: argparse.Namespace) -> Payload:
    """HTMLページのURLと、あれば直接渡す本文を返す。"""
    if not args.url:
        raise ValueError("--type html の場合は --url が必須です。")
    fields: Payload = {"url": args.url}
    if args.content:
        fields["content"] = args.content
    return fields


OVERLAY_BUILDERS: dict[str, Callable[[argparse.Namespace], Payload]] = {
    "map": _map_fields,
    "nav": _nav_fields,
    "markdown": _markdown_fields,
    "image": _image_fields,
    "html": _html_fields,
}


def send_payload(payload: Payload, dashboard_url: str, dashboard_token: str) -> str:
    """ARGOSダッシュボードAPIへpayloadを送信する。"""
    headers = {"Content-Type": "application/json"}
    if dashboard_token:
        headers["Authorization"] = f"Bearer {dashboard_token}"
    req = urllib.request.Request(
        dashboard_url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=SEND_TIMEOUT_SECONDS) as res:
        return res.read().decode("utf-8")


def main(argv: list[str] | None = None) -> int:
    """CLIエントリポイント。"""
    parser = argparse.ArgumentParser(description="ARGOSダッシュボードにオーバーレイイベントを送信します。")
    parser.add_argument("-t", "--type", choices=["map", "nav", "markdown", "image", "html", "clear", "swap"],
                        help="表示タイプ（clearで非表示、swapで左右スワップ）")
    parser.add_argument("--target-slot", choices=["center", "right", "all"], default="right",
                        help="対象スロット（center または right、デフォルトは right。all は clear のとき中央と右をすべて消す）")
    parser.add_argument("--preset", choices=sorted(MAP_PRESETS),
                        help="よく使う地図プリセット")
    parser.add_argument("--title", help="表示タイトル")
    parser.add_argument("--url", help="コンテンツURL（または画像・HTMLのパス）")
    parser.add_argument("--content", help="直接渡すテキストデータ（Markdownなど）")
    parser.add_argument("-f", "--file", help="読み込むローカルファイルパス（Markdown等用）")
    parser.add_argument("--lat", type=float, help="緯度（単一地図用）")
    parser.add_argument("--lng", type=float, help="経度（単一地図用）")
    parser.add_argument("--color", help="マーカー色（単一地図用、例: #ff9900）")
    parser.add_argument("--zoom", type=int, default=DEFAULT_ZOOM, help="ズームレベル（地図用、デフォルト13）")
    parser.add_argument("--orientation", choices=["north", "heading"], default="north",
                        help="ナビ地図の向き（north=北上、heading=進行方向上）")
    parser.add_argument("--interval-ms", type=int, default=2000,
                        help="ナビ地図の現在地更新間隔ミリ秒（デフォルト2000）")
    parser.add_argument("--zoom-offset", type=int, default=0, help="自動ズーム後の追加ズームレベル（地図用、デフォルト0）")
    parser.add_argument("--label-mode", choices=["permanent", "hover", "popup"], default="permanent",
                        help="地図ラベルの表示方法（permanent=常時表示、hover=ホバー時、popup=タップ時のみ）")
    parser.add_argument("--cur-lat", type=float, help="現在地の緯度（地図の現在地表示用）")
    parser.add_argument("--cur-lng", type=float, help="現在地の経度（地図の現在地表示用）")
    parser.add_argument("--current-location", action="store_true",
                        help="ARGOSの /api/location から現在地を取得して地図に含める")
    parser.add_argument("--no-follow-current", dest="follow_current", action="store_false",
                        help="地図表示後に現在地マーカーを自動追従させない")
    parser.set_defaults(follow_current=True)
    parser.add_argument("-p", "--point", action="append", help="複数目的地リスト（書式: lat,lng,title,color。colorは任意）。複数指定可能。")
    parser.add_argument("--route", action="store_true", help="目的地間（および現在地）の道路沿いのルートを描画する")
    parser.add_argument("--osrm-url", help="OSRMサーバーのURL（デフォルトは設定の OSRM_URL）")
    parser.add_argument("--dry-run", action="store_true", help="HTTP送信せずpayload JSONだけ表示する")
    
    args = parser.parse_args(argv)
    
    # 環境変数の読み込み
    env_vars = project_environment()
    connection = DashboardConnection.from_environment(env_vars)
    
    # OSRM_URLのデフォルト設定
    if not args.osrm_url:
        args.osrm_url = env_vars.get("OSRM_URL")
    
    dashboard_url = f"http://{connection.host}:{connection.port}/api/events"
    
    try:
        apply_preset(args)
        if not args.type:
            raise ValueError("--type または --preset を指定してください")
        if args.current_location:
            args.cur_lat, args.cur_lng = fetch_current_location(connection)
        payload = build_payload(args)
        if args.dry_run:
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        response_body = send_payload(payload, dashboard_url, connection.token)
        print(f"Success: {response_body}")
        return 0
    except Exception as e:
        print(f"Failed to send overlay event: {e}")
        return 1

if __name__ == "__main__":
    import sys
    sys.exit(main())
