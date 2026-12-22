"""天気予報の表示スクリプトのテスト。"""

from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest

import show_weather_forecast as weather

DAILY = {
    "time": ["2026-12-22", "2026-12-23"],
    "weather_code": [0, 61],
    "temperature_2m_max": [12.5, 9],
    "temperature_2m_min": [3, None],
    "precipitation_probability_max": [10, 80],
}


@pytest.mark.parametrize(
    ("code", "name"),
    [(0, "晴れ"), (2, "晴れ時々曇り"), (3, "曇り"), (48, "霧"), (55, "霧雨"), (81, "雨"), (86, "雪"), (99, "雷雨"), (4, "不明"), (None, "不明")],
)
def test_weather_name_maps_wmo_codes(code: int | None, name: str) -> None:
    """WMO の天気コードを日本語の天気名にし、知らないコードは「不明」にする。"""
    assert weather.weather_name(code) == name


def test_format_value_hides_missing_values() -> None:
    """欠測値はゼロにせず「—」にする。"""
    assert weather.format_value(12.5, "℃") == "12.5℃"
    assert weather.format_value(None, "℃") == "—"
    assert weather.format_value(True, "%") == "—"
    assert weather.format_value(float("nan"), "%") == "—"


def test_build_content_makes_table_for_period() -> None:
    """期間の日数分の行を作り、地名に紛れた記号は表から外す。"""
    content = weather.build_content({"daily": DAILY}, "名古屋|# 見出し", "tomorrow")

    assert "| 12/23（水） | 雨 | 9℃ / — | 80% |" in content
    assert "| 12/22" not in content
    assert "|#" not in content.splitlines()[0]


def test_build_content_rejects_short_forecast() -> None:
    """必要な日数の予報がなければ、その旨の誤りにする。"""
    with pytest.raises(ValueError, match="必要な日付"):
        weather.build_content({"daily": DAILY}, "名古屋", "week")


def test_fetch_forecast_validates_range_and_response() -> None:
    """範囲外の座標と、誤りを返した応答をはじく。"""
    with pytest.raises(ValueError, match="範囲外"):
        weather.fetch_forecast(91, 0)
    with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps({"error": True}).encode())):
        with pytest.raises(ValueError, match="正常な応答"):
            weather.fetch_forecast(35, 136)
    with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps({"daily": DAILY}).encode())):
        assert weather.fetch_forecast(35, 136) == {"daily": DAILY}


def _connection(token: str = "token") -> object:
    """テスト用のダッシュボード接続先を作る。"""
    return weather.send_overlay.DashboardConnection("127.0.0.1", "8765", token)


def test_main_dry_run_uses_current_location(capsys: pytest.CaptureFixture[str]) -> None:
    """場所の指定がなければ現在地で予報を出し、dry-run では payload を表示する。"""
    with patch.object(weather.send_overlay.DashboardConnection, "from_environment", return_value=_connection()), \
            patch.object(weather.send_overlay, "fetch_current_location", return_value=(35.0, 136.0)), \
            patch.object(weather, "fetch_forecast", return_value={"daily": DAILY}):
        assert weather.main(["--dry-run"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["title"] == "天気予報（今日）"
    assert "現在地周辺" in payload["content"]


def test_main_falls_back_to_default_location_and_sends(capsys: pytest.CaptureFixture[str]) -> None:
    """現在地が取れなければ既定の地点を使い、通知 API へ送る。"""
    with patch.object(weather.send_overlay.DashboardConnection, "from_environment", return_value=_connection()), \
            patch.object(weather.send_overlay, "fetch_current_location", side_effect=RuntimeError("no gps")), \
            patch.object(weather, "default_location", return_value=(35.0, 136.0, "既定地点")), \
            patch.object(weather, "fetch_forecast", return_value={"daily": DAILY}), \
            patch.object(weather.send_overlay, "send_payload") as send:
        assert weather.main([]) == 0

    send.assert_called_once()
    assert "既定地点の今日の天気予報を出したよ。" in capsys.readouterr().out


def test_main_reports_errors(capsys: pytest.CaptureFixture[str]) -> None:
    """トークンがない、地名が見つからないときは理由を出して終了コード 1 にする。"""
    with patch.object(weather.send_overlay.DashboardConnection, "from_environment", return_value=_connection("")):
        assert weather.main([]) == 1
    with patch.object(weather.send_overlay.DashboardConnection, "from_environment", return_value=_connection()), \
            patch.object(weather, "geocode_place", return_value=None):
        assert weather.main(["-q", "どこか"]) == 1
    with patch.object(weather.send_overlay.DashboardConnection, "from_environment", return_value=_connection()), \
            patch.object(weather, "geocode_place", return_value=(35.0, 136.0, "名古屋")), \
            patch.object(weather, "fetch_forecast", return_value={"daily": DAILY}):
        assert weather.main(["-q", "名古屋", "--dry-run", "--period", "tomorrow"]) == 0
    assert "TOKEN" in capsys.readouterr().err
