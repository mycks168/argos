"""現在地スクリプトのテスト。"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

import current_location
from current_location import Location, LocationError

URL = "http://argos:9000/api/location"
AVAILABLE = {"available": True, "lat": 35.077171, "lng": 136.999861, "updated_at": "2026-12-20T23:21:00Z", "source": "remote"}


class FakeResponse(io.BytesIO):
    """urlopen の応答の代わり。with 文で使える。"""

    def __enter__(self) -> FakeResponse:
        """自分自身を返す。"""
        return self

    def __exit__(self, *_exc: object) -> None:
        """何もしない。"""


def answer(monkeypatch: pytest.MonkeyPatch, reply: object) -> list[object]:
    """urlopen を差し替え、reply が例外なら投げ、そうでなければ JSON で返す。送った要求を記録する。"""
    requests: list[object] = []

    def fake_urlopen(request: object, **_options: object) -> FakeResponse:
        """要求を記録して決めておいた応答を返す。"""
        requests.append(request)
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(json.dumps(reply).encode("utf-8"))

    monkeypatch.setattr(current_location.urllib.request, "urlopen", fake_urlopen)
    return requests


def test_location_url_uses_defaults_and_settings() -> None:
    """設定がなければ既定の接続先、あれば設定の値を使う。"""
    assert current_location.location_url({}) == "http://127.0.0.1:8765/api/location"
    assert current_location.location_url({"ARGOS_DASHBOARD_HOST": "argos", "ARGOS_DASHBOARD_PORT": "9000"}) == URL


def test_fetch_location_sends_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """トークンを付けて問い合わせ、現在地を返す。"""
    requests = answer(monkeypatch, AVAILABLE)

    assert current_location.fetch_location(URL, "secret") == Location(35.077171, 136.999861, "2026-12-20T23:21:00Z", "remote")
    assert requests[0].get_header("Authorization") == "Bearer secret"


def test_fetch_location_without_token_sends_no_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """トークンがなければ認証ヘッダーを付けず、欠けた項目は空にする。"""
    requests = answer(monkeypatch, {"available": True, "lat": 1, "lng": 2})

    assert current_location.fetch_location(URL, "") == Location(1.0, 2.0, "", "")
    assert requests[0].get_header("Authorization") is None


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (urllib.error.HTTPError(URL, 401, "Unauthorized", None, None), "HTTP 401"),
        (urllib.error.URLError("refused"), "つながらなかった"),
        (TimeoutError("timed out"), "つながらなかった"),
        ({"available": False}, "まだ分からない"),
    ],
)
def test_fetch_location_failures(monkeypatch: pytest.MonkeyPatch, reply: object, message: str) -> None:
    """認証・通信の失敗と未取得を、読み上げられる失敗にする。"""
    answer(monkeypatch, reply)

    with pytest.raises(LocationError, match=message):
        current_location.fetch_location(URL, "secret")


def test_format_updated_at() -> None:
    """ISO 形式は日本時間にし、読めなければそのまま返す。"""
    assert current_location.format_updated_at("2026-12-20T23:21:00Z") == "12/21 08:21"
    assert current_location.format_updated_at("不明") == "不明"


def test_describe() -> None:
    """座標を5桁にして、更新時刻と取得元を添える。"""
    location = Location(35.077171, 136.999861, "2026-12-20T23:21:00Z", "remote")

    assert current_location.describe(location) == "現在地は緯度 35.07717、経度 136.99986（12/21 08:21 更新、取得元 remote）"


def test_main_prints_location(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """設定の接続先とトークンで現在地を取り、標準出力に出す。"""
    monkeypatch.setattr(
        current_location,
        "project_environment",
        lambda: {"ARGOS_DASHBOARD_HOST": "argos", "ARGOS_DASHBOARD_PORT": "9000", "ARGOS_DASHBOARD_TOKEN": "secret"},
    )
    requests = answer(monkeypatch, AVAILABLE)

    assert current_location.main() == 0
    assert "緯度 35.07717" in capsys.readouterr().out
    assert requests[0].full_url == URL


def test_main_reports_failure(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """取れなければ理由を標準エラーに出して 1 を返す。"""
    monkeypatch.setattr(current_location, "project_environment", dict)
    answer(monkeypatch, {"available": False})

    assert current_location.main() == 1
    assert "まだ分からない" in capsys.readouterr().err


def test_script_exits_with_main_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """スクリプトとして実行すると main の結果を終了コードにする。つながらない接続先なら 1。"""
    import runpy

    monkeypatch.setenv("ARGOS_DASHBOARD_HOST", "127.0.0.1")
    monkeypatch.setenv("ARGOS_DASHBOARD_PORT", "1")

    with pytest.raises(SystemExit) as exited:
        runpy.run_path(current_location.__file__, run_name="__main__")
    assert exited.value.code == 1
