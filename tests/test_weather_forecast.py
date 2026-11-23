"""天気予報の表示、欠測と失敗、ルーティング定義のテスト。"""

import importlib.util
import io
import json
from pathlib import Path

import pytest


@pytest.fixture
def weather(monkeypatch):
    """スキルのスクリプトを読み、外部への表示を止める。"""
    path = Path(__file__).resolve().parents[1] / "skills/dashboard-overlay/scripts/show_weather_forecast.py"
    spec = importlib.util.spec_from_file_location("weather_forecast_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("ARGOS_DASHBOARD_TOKEN", "test")
    monkeypatch.setattr(module.send_overlay, "load_env_vars", lambda: {"ARGOS_DASHBOARD_TOKEN": "test"})
    monkeypatch.setattr(module.send_overlay, "fetch_current_location", lambda *args: (35, 137))
    return module


@pytest.fixture
def forecast():
    """7日間の予報データを用意する。"""
    return {"daily": {"time": [f"2026-11-{23+i}" for i in range(7)],
                      "weather_code": [0, 61, 3, 71, 95, 45, None],
                      "temperature_2m_max": [20] * 7, "temperature_2m_min": [10] * 7,
                      "precipitation_probability_max": [None, 80, 30, 60, 90, 20, 10]}}


@pytest.mark.parametrize("code,name", [(0, "晴れ"), (2, "晴れ時々曇り"), (3, "曇り"), (45, "霧"),
                                           (51, "霧雨"), (61, "雨"), (71, "雪"), (95, "雷雨"), (999, "不明")])
def test_codes(weather, code, name):
    """天気コードを日本語に変換する。"""
    assert weather.weather_name(code) == name


@pytest.mark.parametrize("period,count", [("today", 1), ("tomorrow", 1), ("week", 7)])
def test_content(weather, forecast, period, count):
    """期間、欠測、出典、Markdownの地名エスケープを確認する。"""
    content = weather.build_content(forecast, "名古屋<script>|\n", period)
    assert content.count("℃ / ") == count
    assert "<script>" not in content
    assert "Open-Meteo" in content and "取得:" in content
    if period == "today":
        assert "11/23" in content and "—" in content
    if period == "tomorrow":
        assert "11/24" in content and "80%" in content and "11/23" not in content.split("取得:")[0]


def test_invalid_and_missing(weather):
    """短い応答や欠測値を正常値として扱わない。"""
    with pytest.raises(ValueError):
        weather.build_content({}, "現在地", "today")
    for value in (None, True, float("nan"), "20"):
        assert weather.format_value(value, "%") == "—"
    with pytest.raises(ValueError):
        weather.fetch_forecast(100, 137)


def test_fetch(weather, forecast, monkeypatch):
    """APIのパラメータとタイムアウト、エラー応答を検証する。"""
    def open_forecast(request, timeout):
        """指定期間と日本時間で取得する要求だけ受け付ける。"""
        assert "forecast_days=7" in request.full_url and "Asia%2FTokyo" in request.full_url
        assert timeout == 8
        return io.BytesIO(json.dumps(forecast).encode())
    monkeypatch.setattr(weather.urllib.request, "urlopen", open_forecast)
    assert weather.fetch_forecast(35, 137) == forecast
    monkeypatch.setattr(weather.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b'{"error":true}'))
    with pytest.raises(ValueError):
        weather.fetch_forecast(35, 137)


def test_main(weather, forecast, monkeypatch, capsys):
    """現在地・指定地の表示とdry-run、認証不足を検証する。"""
    monkeypatch.setattr(weather, "fetch_forecast", lambda *args: forecast)
    sent = []
    monkeypatch.setattr(weather.send_overlay, "send_payload", lambda *args: sent.append(args))
    assert weather.main([]) == 0
    assert sent[0][0]["overlay_type"] == "markdown" and sent[0][2] == "test"
    assert sent[0][0]["url"] == "/static/reader.html"
    monkeypatch.setattr(weather, "geocode_place", lambda query: (35, 137, query))
    assert weather.main(["--query", "名古屋市", "--period", "tomorrow", "--dry-run"]) == 0
    assert len(sent) == 1 and "名古屋市" in capsys.readouterr().out
    monkeypatch.delenv("ARGOS_DASHBOARD_TOKEN", raising=False)
    monkeypatch.setattr(weather.send_overlay, "load_env_vars", lambda: {})
    assert weather.main([]) == 1


def test_failures_do_not_display(weather, monkeypatch, capsys):
    """明示した地名が見つからないときは既定地点で代用しない。"""
    monkeypatch.setattr(weather, "geocode_place", lambda query: None)
    assert weather.main(["--query", "不明な地名"]) == 1
    assert "地名を指定" in capsys.readouterr().err


@pytest.mark.parametrize("source", ["env", "config", "fallback"])
def test_current_location_failure_uses_radar_default(weather, forecast, monkeypatch, tmp_path, capsys, source):
    """GPSがなくても雨雲レーダーと同じ設定の優先順位で予報を取得する。"""
    def no_location(*args):
        """位置取得の失敗を再現する。"""
        raise RuntimeError("GPSなし")
    monkeypatch.setattr(weather.send_overlay, "fetch_current_location", no_location)
    monkeypatch.delenv("ARGOS_DASHBOARD_RAIN_RADAR_DEFAULT", raising=False)
    config = tmp_path / "config.yaml"
    config.write_text("dashboard:\n  rain_radar_default: '34.5,135.5,設定の地点'\n" if source != "fallback" else "{}", encoding="utf-8")
    monkeypatch.setenv("ARGOS_CONFIG_FILE", str(config))
    if source == "env":
        monkeypatch.setenv("ARGOS_DASHBOARD_RAIN_RADAR_DEFAULT", "36,138,環境変数の地点")
    fetched = []
    def fetch(lat, lng):
        """選んだ地点を記録して予報を返す。"""
        fetched.append((lat, lng))
        return forecast
    monkeypatch.setattr(weather, "fetch_forecast", fetch)
    assert weather.main(["--dry-run"]) == 0
    expected = {"env": (36, 138), "config": (34.5, 135.5), "fallback": (35.6895, 139.6917)}
    assert fetched == [expected[source]]
    labels = {"env": "環境変数の地点", "config": "設定の地点", "fallback": "東京"}
    assert labels[source] in capsys.readouterr().out
