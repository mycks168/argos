"""アプリへの送信（IF-06）と、ナビの状態の保存を検証する。"""

from __future__ import annotations

from pathlib import Path

import app_client
import pytest
import trip_state
from app_client import AppCommand, EndpointError
from conftest import TOKEN, FakeApp
from trip_state import Candidate, Trip


def test_send_posts_json_with_bearer_token(environ: dict[str, str], fake_app: FakeApp) -> None:
    """末尾の / を除いた URL に、トークンを付けて JSON を送る。"""
    endpoint = app_client.load_endpoint(environ)
    result = app_client.send(endpoint, AppCommand("navigate", {"destination": "箱根湯本駅", "waypoints": []}))
    assert result.ok
    assert fake_app.received == [{"command": "navigate", "destination": "箱根湯本駅", "waypoints": []}]
    assert fake_app.authorizations == [f"Bearer {TOKEN}"]


def test_send_returns_reason_of_refusal(environ: dict[str, str], fake_app: FakeApp) -> None:
    """HTTP エラーでも、アプリが返した理由を使う。"""
    fake_app.status = 409
    fake_app.reply = {"ok": False, "reason": "ナビ中ではありません"}
    result = app_client.send(app_client.load_endpoint(environ), AppCommand("stop_navigation"))
    assert not result.ok
    assert result.reason == "ナビ中ではありません"


@pytest.mark.parametrize("raw", [b"not json", b"[1]"])
def test_send_rejects_unexpected_reply(environ: dict[str, str], fake_app: FakeApp, raw: bytes) -> None:
    """JSON でない・形が違う応答は失敗にする。"""
    fake_app.raw_reply = raw
    assert not app_client.send(app_client.load_endpoint(environ), AppCommand("show_map")).ok


def test_send_reports_unreachable_app() -> None:
    """つながらないときは理由つきの失敗にする。"""
    result = app_client.send(app_client.Endpoint("http://127.0.0.1:9", "token"), AppCommand("show_map"))
    assert not result.ok
    assert "つながりません" in result.reason


def test_load_endpoint_requires_url_and_token(tmp_path: Path) -> None:
    """URL・トークンのファイル・トークンの中身がなければ設定の不足とする。"""
    with pytest.raises(EndpointError, match="URL"):
        app_client.load_endpoint({})
    missing = {"ARGOS_ANDROID_URL": "http://galaxy:8790", "ARGOS_ANDROID_TOKEN_FILE": str(tmp_path / "none")}
    with pytest.raises(EndpointError, match="読めません"):
        app_client.load_endpoint(missing)
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(EndpointError, match="空"):
        app_client.load_endpoint({**missing, "ARGOS_ANDROID_TOKEN_FILE": str(empty)})


def test_trip_round_trip_and_broken_file(tmp_path: Path) -> None:
    """保存した状態を読み戻せる。壊れていればナビなしとして扱う。"""
    path = trip_state.state_path({"ARGOS_ANDROID_STATE_PATH": str(tmp_path / "a" / "trip.json")})
    trip = Trip("箱根湯本駅", ("小田原駅",), (Candidate("ENEOS", 35.2, 139.1, 1),))
    trip_state.save(path, trip)
    assert trip_state.load(path) == trip
    path.write_text("{broken", encoding="utf-8")
    assert trip_state.load(path) == Trip()
    assert trip_state.load(tmp_path / "missing.json") == Trip()
    assert trip_state.state_path({}).name == "android-trip.json"


def test_with_stop_inserts_by_leg_and_clears_candidates() -> None:
    """候補はルート上の位置の順に経由地へ入り、候補は空になる。"""
    trip = Trip("箱根湯本駅", ("小田原駅",), (Candidate("ENEOS", 35.123456789, 139.1, 0),))
    first = trip.with_stop(trip.candidates[0])
    assert first.waypoints == ("35.123457,139.100000", "小田原駅")
    assert first.candidates == ()
    last = trip.with_stop(Candidate("道の駅", 35.3, 139.2, 5))
    assert last.waypoints == ("小田原駅", "35.300000,139.200000")
