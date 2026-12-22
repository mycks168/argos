"""地図表示の組み立てと、場所検索の段階ごとの処理のテスト。"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import search_and_plot
import send_overlay

MAP_ARGS = dict(
    type="map", target_slot="right", preset=None, title=None, url=None, content=None, file=None,
    lat=None, lng=None, color=None, zoom=13, orientation="north", interval_ms=2000, zoom_offset=0,
    label_mode="permanent", cur_lat=None, cur_lng=None, current_location=False, follow_current=True,
    point=None, route=False, osrm_url=None,
)


def _args(**overrides: object) -> argparse.Namespace:
    """地図の既定値に上書きを重ねた引数を作る。"""
    return argparse.Namespace(**{**MAP_ARGS, **overrides})


def test_map_url_joins_points_and_extra_params() -> None:
    """複数の目的地は | でつないでエスケープし、現在地・ルートの指定もURLと設定へ入れる。"""
    payload = send_overlay.build_payload(_args(
        point=["35,139,A", "36,140,B"], cur_lat=35.0, cur_lng=136.0, osrm_url="http://o/x", route=True,
    ))

    assert "&points=35%2C139%2CA%7C36%2C140%2CB" in payload["url"]
    assert "&cur_lat=35.0&cur_lng=136.0&follow=1&osrm_url=http%3A%2F%2Fo%2Fx&route=1" in payload["url"]
    assert payload["options"]["points"] == ["35,139,A", "36,140,B"]
    assert payload["options"]["follow_current"] is True


def test_single_point_map_defaults_to_tokyo_with_color() -> None:
    """場所の指定がなければ東京を中心にし、色も渡す。"""
    payload = send_overlay.build_payload(_args(color="#ff9900", follow_current=False))

    assert "&lat=35.6895&lng=139.6917&color=%23ff9900" in payload["url"]
    assert "follow" not in payload["url"]


def test_clear_all_and_markdown_file(tmp_path: Path) -> None:
    """all は重なった表示をすべて消し、Markdown はファイルの中身を本文にする。"""
    assert send_overlay.build_payload(_args(type="clear", target_slot="all"))["all_layers"] is True
    note = tmp_path / "note.md"
    note.write_text("# メモ", encoding="utf-8")
    assert send_overlay.build_payload(_args(type="markdown", file=str(note)))["content"] == "# メモ"


def test_send_payload_posts_with_token_and_timeout() -> None:
    """トークンを付けて送り、上限時間を設ける。"""
    with patch("urllib.request.urlopen", return_value=io.BytesIO(b"ok")) as urlopen:
        assert send_overlay.send_payload({"type": "swap_slots"}, "http://127.0.0.1:8765/api/events", "t") == "ok"

    request = urlopen.call_args.args[0]
    assert request.get_header("Authorization") == "Bearer t"
    assert urlopen.call_args.kwargs["timeout"] == send_overlay.SEND_TIMEOUT_SECONDS


def test_main_sends_and_requires_type(capsys: pytest.CaptureFixture[str]) -> None:
    """種類の指定がなければ失敗し、指定があれば送信結果を表示する。"""
    with patch.object(send_overlay, "project_environment", return_value={}):
        assert send_overlay.main([]) == 1
        with patch.object(send_overlay, "send_payload", return_value="{}"):
            assert send_overlay.main(["--type", "swap"]) == 0
    assert "Success" in capsys.readouterr().out


def test_nearest_prefers_closest_candidate() -> None:
    """現在地が分かれば最も近い候補を選ぶ。"""
    candidates = [(39.0, 141.0, "遠い"), (35.1, 136.1, "近い")]

    assert search_and_plot._nearest(candidates, 35.0, 136.0) == (35.1, 136.1, "近い")
    assert search_and_plot._nearest(candidates, None, None) == (39.0, 141.0, "遠い")
    assert search_and_plot._nearest([], 35.0, 136.0) is None


def test_csv_rows_with_bad_coordinates_and_unreadable_files_are_skipped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """座標が読めない行は飛ばし、読めないファイルは警告を出して飛ばす。"""
    assert search_and_plot._row_candidate({"name": "にしね", "latitude": "x", "longitude": "1"}, "にしね") is None
    assert search_and_plot._csv_candidates(tmp_path / "missing.csv", "にしね") == []
    assert "Warning" in capsys.readouterr().out


def test_search_location_prefers_local_and_skips_incomplete_overpass_elements(tmp_path: Path) -> None:
    """ローカルで見つかればそれを返し、Overpass では座標のない要素を飛ばす。"""
    with patch.object(search_and_plot, "search_local_csv", return_value=(1.0, 2.0, "ローカル")):
        assert search_and_plot.search_location("にしね") == (1.0, 2.0, "ローカル")
    elements = {"elements": [{"tags": {"name": "にしね"}}, {"tags": {"name": "別の駅"}, "lat": 1, "lon": 2}]}
    with patch.object(search_and_plot, "DATA_DIR", tmp_path / "none"), \
            patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(elements).encode())):
        assert search_and_plot.search_location("にしね") is None


def test_main_with_current_location_and_route(capsys: pytest.CaptureFixture[str]) -> None:
    """現在地とルートの指定を send_overlay へ渡し、現在地が取れなくても続ける。"""
    with patch.object(search_and_plot, "project_environment", return_value={}), \
            patch.object(search_and_plot.send_overlay, "fetch_current_location", side_effect=RuntimeError("no gps")), \
            patch.object(search_and_plot, "search_location", return_value=(35.0, 136.0, "にしね")), \
            patch.object(search_and_plot.send_overlay, "main", return_value=0) as send_main:
        assert search_and_plot.main(["-q", "にしね", "--current-location", "--route"]) == 0

    send_args = send_main.call_args.args[0]
    assert "--current-location" in send_args and "--route" in send_args
    assert "現在地の取得に失敗" in capsys.readouterr().out


def test_main_stops_when_search_fails(capsys: pytest.CaptureFixture[str]) -> None:
    """検索で例外が出たら、理由を出して終了コード 1 にする。"""
    with patch.object(search_and_plot, "search_location", side_effect=RuntimeError("down")):
        assert search_and_plot.main(["-q", "にしね"]) == 1
    assert "検索中にエラー" in capsys.readouterr().out


def test_main_includes_current_location() -> None:
    """--current-location では、ダッシュボードから取った現在地を地図に入れる。"""
    with patch.object(send_overlay, "project_environment", return_value={}), \
            patch.object(send_overlay, "fetch_current_location", return_value=(35.0, 136.0)), \
            patch.object(send_overlay, "send_payload", return_value="{}") as send:
        assert send_overlay.main(["--type", "map", "--current-location"]) == 0

    assert "&cur_lat=35.0&cur_lng=136.0" in send.call_args.args[0]["url"]


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize(
    ("script", "argv", "code"),
    [("send_overlay.py", [], 1), ("search_and_plot.py", [], 2), ("show_weather_forecast.py", ["--period", "x"], 2)],
)
def test_scripts_exit_with_main_result(script: str, argv: list[str], code: int) -> None:
    """コマンドとして実行すると、main の結果（引数の誤りは 2）を終了コードにする。"""
    import runpy
    import sys

    with patch.object(sys, "argv", [script, *argv]), patch("argos.yaml_config.project_environment", return_value={}):
        with pytest.raises(SystemExit) as exited:
            runpy.run_path(str(SCRIPTS / script), run_name="__main__")
    assert exited.value.code == code
