#!/usr/bin/env python3
"""現在地または指定した場所の天気予報をMarkdownで表示する。"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
import send_overlay
from show_rain_radar import default_location, geocode_place

API_URL = "https://api.open-meteo.com/v1/forecast"
PERIODS = {"today": (0, 1), "tomorrow": (1, 2), "week": (0, 7)}
PERIOD_NAMES = {"today": "今日", "tomorrow": "明日", "week": "週間"}


def weather_name(code: int | None) -> str:
    """Open-MeteoのWMO天気コードを日本語へ変える。"""
    if code == 0:
        return "晴れ"
    if code in (1, 2):
        return "晴れ時々曇り"
    if code == 3:
        return "曇り"
    if code in (45, 48):
        return "霧"
    if code in (51, 53, 55, 56, 57):
        return "霧雨"
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        return "雨"
    if code in (71, 73, 75, 77, 85, 86):
        return "雪"
    if code in (95, 96, 99):
        return "雷雨"
    return "不明"


def fetch_forecast(lat: float, lng: float) -> dict:
    """7日間の日別予報を取得する。通信には上限時間を設ける。"""
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("緯度・経度が範囲外です。")
    params = urllib.parse.urlencode({
        "latitude": lat, "longitude": lng, "timezone": "Asia/Tokyo",
        "forecast_days": 7,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    request = urllib.request.Request(f"{API_URL}?{params}", headers={"User-Agent": "argos-weather/1.0"})
    with urllib.request.urlopen(request, timeout=8) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("天気予報の取得先から正常な応答がありません。")
    return data


def format_value(value: object, unit: str) -> str:
    """欠測値はゼロにせず、数値だけ単位付きで表示する。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "—"
    return f"{value:g}{unit}"


def build_content(data: dict, label: str, period: str) -> str:
    """日付・天気・気温・降水確率の表を作り、取得日時と出典を付ける。"""
    daily = data.get("daily", {})
    start, end = PERIODS[period]
    dates = daily.get("time", [])
    if not isinstance(dates, list) or len(dates) < end:
        raise ValueError("必要な日付の天気予報がありません。")
    # 地名からMarkdownの表や見出しを挿入できないようにする。
    safe_label = "".join(c for c in label if c.isalnum() or c in " ー・（）()")[:80]
    lines = [f"## {safe_label}の天気予報（{PERIOD_NAMES[period]}）", "",
             "| 日付 | 天気 | 最高 / 最低 | 降水確率※ |", "| --- | --- | --- | --- |"]
    for index in range(start, end):
        day = datetime.strptime(dates[index], "%Y-%m-%d")
        values = {}
        for key in ("weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max"):
            series = daily.get(key, [])
            values[key] = series[index] if isinstance(series, list) and index < len(series) else None
        code = values["weather_code"]
        name = weather_name(code) if isinstance(code, int) else "不明"
        high = format_value(values["temperature_2m_max"], "℃")
        low = format_value(values["temperature_2m_min"], "℃")
        rain = format_value(values["precipitation_probability_max"], "%")
        lines.append(f"| {day:%m/%d}（{'月火水木金土日'[day.weekday()]}） | {name} | {high} / {low} | {rain} |")
    fetched = datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%m/%d %H:%M")
    lines.extend(["", "※その日の時間別降水確率の最大値。時刻は日本時間。",
                  f"取得: {fetched}。自動更新なし。最新情報はもう一度表示して確認。", "",
                  "予報データ: [Open-Meteo](https://open-meteo.com/)（CC BY 4.0）。雨雲レーダーとは別の予報です。"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """位置と予報を取得し、認証済みの通知APIで表示する。"""
    parser = argparse.ArgumentParser(description="天気予報をダッシュボードに表示します。")
    parser.add_argument("--query", "-q", default="")
    parser.add_argument("--period", choices=PERIODS, default="today")
    parser.add_argument("--target-slot", choices=("center", "right"), default="center")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    env = send_overlay.load_env_vars()
    host = os.environ.get("ARGOS_DASHBOARD_HOST") or env.get("ARGOS_DASHBOARD_HOST", "127.0.0.1")
    port = os.environ.get("ARGOS_DASHBOARD_PORT") or env.get("ARGOS_DASHBOARD_PORT", "8765")
    token = os.environ.get("ARGOS_DASHBOARD_TOKEN") or env.get("ARGOS_DASHBOARD_TOKEN", "")
    try:
        if not args.dry_run and not token:
            raise ValueError("ARGOS_DASHBOARD_TOKEN が設定されていません。")
        if args.query.strip():
            target = geocode_place(args.query)
            if target is None:
                raise ValueError("指定された場所が見つかりません。地名を指定してください。")
            lat, lng, label = target
        else:
            try:
                lat, lng = send_overlay.fetch_current_location(host, port)
                label = "現在地周辺"
            except Exception:
                # 雨雲レーダーと同じ環境変数・設定ファイル・最終既定値を使う。
                lat, lng, label = default_location()
        content = build_content(fetch_forecast(lat, lng), label, args.period)
        payload = {"type": "overlay", "overlay_type": "markdown", "target_slot": args.target_slot,
                   "title": f"天気予報（{PERIOD_NAMES[args.period]}）", "content": content,
                   "url": "/static/reader.html"}
        if args.dry_run:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            send_overlay.send_payload(payload, f"http://{host}:{port}/api/events", token)
            print(f"{label}の{PERIOD_NAMES[args.period]}の天気予報を出したよ。")
        return 0
    except Exception as exc:
        print(f"天気予報を表示できませんでした: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
