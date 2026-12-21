"""ダッシュボードの接続先と現在地取得のテスト。"""

from __future__ import annotations

import io
import json

import pytest
import send_overlay
import show_rain_radar

CONNECTION = send_overlay.DashboardConnection(host="argos", port="9000", token="secret")


class FakeResponse(io.BytesIO):
    """urlopen の応答の代わり。with 文で使える。"""

    def __enter__(self) -> FakeResponse:
        """自分自身を返す。"""
        return self

    def __exit__(self, *_exc: object) -> None:
        """何もしない。"""


def answer_location(monkeypatch: pytest.MonkeyPatch, payload: dict[str, object]) -> list[object]:
    """/api/location への問い合わせに payload を返し、送った要求を記録する。"""
    requests: list[object] = []

    def fake_urlopen(request: object, **_options: object) -> FakeResponse:
        """要求を記録して決めておいた応答を返す。"""
        requests.append(request)
        return FakeResponse(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(send_overlay.urllib.request, "urlopen", fake_urlopen)
    return requests


def test_connection_from_environment_uses_defaults_and_overrides() -> None:
    """設定がなければ既定の接続先、あれば設定の値とトークンを使う。"""
    assert send_overlay.DashboardConnection.from_environment({}) == send_overlay.DashboardConnection(
        host="127.0.0.1", port="8765", token=""
    )
    custom = send_overlay.DashboardConnection.from_environment(
        {"ARGOS_DASHBOARD_HOST": "argos", "ARGOS_DASHBOARD_PORT": 9000, "ARGOS_DASHBOARD_TOKEN": "secret"}
    )
    assert custom == CONNECTION


def test_fetch_current_location_sends_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """トークンを付けて現在地を問い合わせ、座標を返す。"""
    requests = answer_location(monkeypatch, {"available": True, "lat": 35.1, "lng": 136.9})

    assert send_overlay.fetch_current_location(CONNECTION) == (35.1, 136.9)
    assert requests[0].full_url == "http://argos:9000/api/location"
    assert requests[0].get_header("Authorization") == "Bearer secret"


def test_fetch_current_location_without_token_sends_no_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """トークンがなければ認証ヘッダーを付けない。"""
    requests = answer_location(monkeypatch, {"available": True, "lat": 35.1, "lng": 136.9})

    send_overlay.fetch_current_location(send_overlay.DashboardConnection(host="argos", port="9000", token=""))

    assert requests[0].get_header("Authorization") is None


def test_fetch_current_location_raises_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """現在地がまだ取れていなければ失敗にする。"""
    answer_location(monkeypatch, {"available": False})

    with pytest.raises(RuntimeError, match="現在地を取得できません"):
        send_overlay.fetch_current_location(CONNECTION)


def test_radar_target_uses_current_location_with_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """地名がなければ、接続先を使って取った現在地を表示位置にする。"""
    received: list[object] = []
    monkeypatch.setattr(
        show_rain_radar.send_overlay, "fetch_current_location", lambda connection: received.append(connection) or (35.1, 136.9)
    )

    target = show_rain_radar.resolve_radar_target(lat=None, lng=None, query="", label="", connection=CONNECTION)

    assert target == (35.1, 136.9, "現在地")
    assert received == [CONNECTION]


def test_radar_target_falls_back_when_location_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """現在地が取れなければ既定の地点を使う。"""

    def fail(_connection: object) -> tuple[float, float]:
        """現在地の取得に失敗する。"""
        raise RuntimeError("401")

    monkeypatch.setattr(show_rain_radar.send_overlay, "fetch_current_location", fail)
    monkeypatch.setattr(show_rain_radar, "default_location", lambda: (35.0, 136.0, "既定"))

    assert show_rain_radar.resolve_radar_target(lat=None, lng=None, query="", label="", connection=CONNECTION) == (
        35.0,
        136.0,
        "既定",
    )
