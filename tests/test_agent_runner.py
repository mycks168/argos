from __future__ import annotations

import json
import time
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import pytest
import requests

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.services.agent.runner.job_store import AgentJobStore
from argos.services.agent.runner.agent_runner import AgentRunner, AgentSlotBusyError
from argos.services.agent.runner.client import RunnerAgentClient, RunnerSlotBusyError
from argos.services.agent.runner.server import AgentRunnerServer


def _settings(tmp_path: Path) -> Settings:
    """Runnerテスト用の最小設定を返す。"""
    return Settings(
        agent_provider="codex",
        agent_state_path=str(tmp_path / "agent-sessions.json"),
        agent_slots=(AgentSlot("作業", "codex", str(tmp_path)),),
        stt_gateway_url="",
        stt_language="ja",
        stt_gateway_token="",
        tts_filter_url="",
        tts_filter_token="",
        tts_delimiters="。！？!?",
        voicevox_url="",
        voicevox_speaker=2,
        voicevox_sample_rate=48000,
        voicevox_speed_scale=1.0,
        audio_input_device="in",
        audio_output_device="out",
        audio_output_card="",
        audio_output_volume=90,
        audio_sample_rate=16000,
        lcd_enabled=False,
        lcd_width=76,
        lcd_height=284,
        lcd_x_offset=82,
        lcd_y_offset=18,
        lcd_dc_pin="D25",
        lcd_cs_pin="D5",
        lcd_reset_pin="D24",
        lcd_baudrate=4_000_000,
        lcd_font_path="",
        lcd_font_size=16,
        dashboard_enabled=False,
        dashboard_host="127.0.0.1",
        dashboard_port=8765,
        dashboard_token="",
        ptt_gpio=17,
        silence_rms_threshold=200,
        dry_run=True,
        codex_home="",
        codex_model="",
        codex_sandbox="workspace-write",
        codex_bypass_sandbox=False,
        codex_approval_policy="on-request",
        codex_extra_args=(),
        antigravity_command="agy",
        antigravity_home=str(tmp_path / "ag"),
        antigravity_extra_args=(),
        agent_runner_url="http://127.0.0.1:28765",
        agent_runner_token="token",
        agent_runner_state_dir=str(tmp_path / "runner"),
    )


class FakeAgentClient:
    """Runnerテスト用の偽エージェント。"""

    reset_count = 0

    @property
    def current_name(self) -> str:
        """現在スロット名を返す。"""
        return "作業"

    @property
    def current_provider(self) -> str:
        """現在providerを返す。"""
        return "codex"

    def next_slot(self) -> str:
        """次スロットへ切り替える。"""
        return "作業"

    def reset_current(self) -> None:
        """リセット回数を記録する。"""
        FakeAgentClient.reset_count += 1

    def ask(self, prompt: str) -> str:
        """応答を返す。"""
        return "".join(self.ask_stream(prompt))

    def ask_stream(self, prompt: str):
        """応答チャンクを返す。"""
        yield f"応答:{prompt}"


def test_agent_runner_persists_completed_job(tmp_path):
    """Runnerがジョブ結果と配信状態を保存できる。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())

    job = runner.start_job("作業", "codex", "こんにちは")
    for _ in range(20):
        current = runner.get_job(job.job_id)
        if current and current.status == "completed":
            break
        time.sleep(0.05)

    current = runner.get_job(job.job_id)
    assert current is not None
    assert current.status == "completed"
    assert current.response_target == "local"
    assert Path(current.result_path).read_text(encoding="utf-8") == "応答:こんにちは"
    assert runner.list_undelivered()[0].job_id == job.job_id

    delivered = runner.mark_delivered(job.job_id)
    assert delivered is not None
    assert delivered.status == "delivered"
    assert runner.list_undelivered() == []


def test_agent_job_store_locks_delivery_until_lease_expires(tmp_path, monkeypatch):
    """通常処理と未配信回収が同じジョブの配信権を同時に取得しない。"""
    now = {"value": 1_000.0}
    monkeypatch.setattr("argos.services.agent.runner.job_store.time.time", lambda: now["value"])
    store = AgentJobStore(tmp_path / "runner")
    job = store.create(AgentSlot("作業", "codex", str(tmp_path)), "発話", delivery_owner="foreground")
    job.status = "completed"
    store.save(job)

    assert store.list_undelivered() == []
    assert store.claim(job.job_id, "recovery") is None

    now["value"] += 31
    claimed = store.claim_undelivered("recovery")
    assert [item.job_id for item in claimed] == [job.job_id]
    assert store.mark_delivered(job.job_id, "foreground") is None
    assert store.mark_delivered(job.job_id, "recovery").status == "delivered"


def test_agent_job_store_loads_legacy_job_without_response_target(tmp_path):
    """応答先を持たない旧ジョブは母艦向けとして読み込む。"""
    state_dir = tmp_path / "runner"
    store = AgentJobStore(state_dir)
    slot = AgentSlot("作業", "codex", str(tmp_path))
    job = store.create(slot, "旧ジョブ")
    job_path = state_dir / "jobs" / job.job_id / "job.json"
    payload = json.loads(job_path.read_text(encoding="utf-8"))
    payload.pop("response_target")
    job_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = store.load(job.job_id)

    assert loaded is not None
    assert loaded.response_target == "local"


def test_agent_runner_rejects_new_job_while_same_slot_is_busy(tmp_path, monkeypatch):
    """同一スロットで実行中のジョブがある間は新規ジョブを競合として拒否する。"""
    store = AgentJobStore(tmp_path / "runner")
    started = Event()
    release = Event()

    class SlowAgentClient:
        def ask_stream(self, prompt: str):
            started.set()
            release.wait(timeout=5)
            yield "応答"

        def reset_current(self) -> None:
            pass

    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: SlowAgentClient())

    first = runner.start_job("作業", "codex", "1回目")
    started.wait(timeout=5)
    try:
        runner.start_job("作業", "codex", "2回目")
    except AgentSlotBusyError as exc:
        assert exc.job.job_id == first.job_id
    else:
        raise AssertionError("AgentSlotBusyError が発生しませんでした")

    release.set()
    for _ in range(20):
        current = runner.get_job(first.job_id)
        if current and current.status == "completed":
            break
        time.sleep(0.05)
    assert runner.get_job(first.job_id).status == "completed"


def test_agent_runner_marks_interrupted_jobs_failed_on_startup(tmp_path):
    """Runner再起動後は実行スレッドを失った未完了ジョブを失敗扱いにする。"""
    store = AgentJobStore(tmp_path / "runner")
    settings = _settings(tmp_path)
    job = store.create(settings.agent_slots[0], "古い発話")
    job.status = "running"
    store.save(job)

    runner = AgentRunner(settings, store, client_factory=lambda _settings, _slot: FakeAgentClient())

    recovered = runner.get_job(job.job_id)
    assert recovered is not None
    assert recovered.status == "failed"
    assert "再起動" in Path(recovered.error_path).read_text(encoding="utf-8")


def test_agent_runner_resets_slot(tmp_path):
    """Runner経由でスロットのセッションリセットを呼べる。"""
    FakeAgentClient.reset_count = 0
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())

    runner.reset_slot("作業", "codex")

    assert FakeAgentClient.reset_count == 1


def test_runner_agent_client_polls_until_completed(monkeypatch, tmp_path):
    """ARGOS側Runnerクライアントがジョブ完了までポーリングする。"""
    calls: list[tuple[str, str, dict[str, object]]] = []

    class Response:
        def __init__(self, payload: dict[str, object], status_code: int = 200) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **kwargs: object) -> Response:
        """Runner APIの偽レスポンスを返す。"""
        calls.append((method, url, kwargs))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-1", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-1"):
            return Response({"job_id": "job-1", "status": "completed", "result": "完了"})
        if method == "POST" and url.endswith("/api/jobs/job-1/deliver"):
            return Response({"job_id": "job-1", "status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    assert list(client.ask_stream("やって")) == ["完了"]
    assert calls[0][2]["headers"]["Authorization"] == "Bearer token"
    assert calls[0][2]["json"]["response_target"] == "local"
    assert calls[-1][1].endswith("/api/jobs/job-1/deliver")


def test_runner_agent_client_marks_terminal_response_target(monkeypatch, tmp_path):
    """Terminalコンテキストでは作成ジョブの応答先をterminalにする。"""
    calls: list[tuple[str, str, dict[str, object]]] = []

    class Response:
        """Runner APIの偽HTTPレスポンス。"""

        status_code = 200
        text = ""

        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **kwargs: object) -> Response:
        """ジョブ作成内容を記録して完了応答を返す。"""
        calls.append((method, url, kwargs))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-terminal", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-terminal"):
            return Response({"job_id": "job-terminal", "status": "completed", "result": "完了"})
        if method == "POST" and url.endswith("/api/jobs/job-terminal/deliver"):
            return Response({"job_id": "job-terminal", "status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    with client.response_target("terminal"):
        assert list(client.ask_stream("やって")) == ["完了"]

    assert calls[0][2]["json"]["response_target"] == "terminal"


def test_runner_agent_client_defers_terminal_delivery_until_acknowledged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Web端末ターンは完了通知だけを返し、SSE送信側の確認後に配信済みにする。"""
    calls: list[tuple[str, str]] = []
    completed_jobs: list[str] = []

    class Response:
        """Runner APIの固定レスポンス。"""

        status_code = 200
        text = ""

        def __init__(self, payload: dict[str, object]) -> None:
            """返却するJSONを保持する。"""
            self._payload = payload

        def json(self) -> dict[str, object]:
            """固定JSONを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """ジョブ完了と配信確認APIを再現する。"""
        calls.append((method, url))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-terminal", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-terminal"):
            return Response({"status": "completed", "result": "完成回答"})
        if method == "POST" and url.endswith("/api/jobs/job-terminal/deliver"):
            return Response({"status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    with client.response_target("terminal", completed_jobs.append):
        assert list(client.ask_stream("確認")) == ["完成回答"]

    assert completed_jobs == ["job-terminal"]
    assert not any(url.endswith("/deliver") for _method, url in calls)
    client.mark_delivered(completed_jobs[0])
    assert calls[-1][1].endswith("/api/jobs/job-terminal/deliver")


def test_runner_agent_client_streams_partial_output(monkeypatch, tmp_path):
    """実行中でも逐次flushされたoutputの差分をチャンクとして返す。"""
    calls: list[tuple[str, str]] = []
    states = iter(
        [
            {"job_id": "job-1", "status": "running", "output": "こん"},
            {"job_id": "job-1", "status": "running", "output": "こんにち"},
            {"job_id": "job-1", "status": "completed", "output": "こんにちは", "result": "こんにちは"},
        ]
    )

    class Response:
        def __init__(self, payload: dict[str, object]) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = 200
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """段階的に出力が増えるジョブ状態の偽レスポンスを返す。"""
        calls.append((method, url))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-1", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-1"):
            return Response(next(states))
        if method == "POST" and url.endswith("/api/jobs/job-1/deliver"):
            return Response({"job_id": "job-1", "status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    monkeypatch.setattr("argos.services.agent.runner.client.time.sleep", lambda _seconds: None)
    client = RunnerAgentClient(_settings(tmp_path))

    assert list(client.ask_stream("やって")) == ["こん", "にち", "は"]


def test_runner_agent_client_retries_transient_polling_error(monkeypatch, tmp_path):
    """ポーリングが一時的に失敗しても、ジョブが生きていれば諦めずに継続する。"""
    calls: list[tuple[str, str]] = []
    get_attempts = {"count": 0}

    class Response:
        def __init__(self, payload: dict[str, object]) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = 200
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """GETの最初の2回だけ接続エラーを起こす偽レスポンスを返す。"""
        calls.append((method, url))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-1", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-1"):
            get_attempts["count"] += 1
            if get_attempts["count"] <= 2:
                raise requests.exceptions.ReadTimeout("read timed out")
            return Response({"job_id": "job-1", "status": "completed", "result": "完了"})
        if method == "POST" and url.endswith("/api/jobs/job-1/deliver"):
            return Response({"job_id": "job-1", "status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    monkeypatch.setattr("argos.services.agent.runner.client.time.sleep", lambda _seconds: None)
    client = RunnerAgentClient(_settings(tmp_path))

    assert list(client.ask_stream("やって")) == ["完了"]
    assert get_attempts["count"] == 3


def test_runner_agent_client_reports_busy_slot(monkeypatch, tmp_path):
    """Runnerが409を返した場合は現在処理中であることを例外へ含める。"""

    class Response:
        def __init__(self, payload: dict[str, object], status_code: int = 200) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """ジョブ作成で競合を返す。"""
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"error": "スロット 作業 は既に応答処理中です"}, status_code=409)
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    try:
        list(client.ask_stream("やって"))
    except RunnerSlotBusyError as exc:
        assert "応答処理中" in str(exc)
    else:
        raise AssertionError("RunnerSlotBusyError が発生しませんでした")


def test_runner_agent_client_handles_failed_job(monkeypatch, tmp_path):
    """Runnerジョブ失敗時は配信済みにして例外を返す。"""
    calls: list[tuple[str, str]] = []

    class Response:
        def __init__(self, payload: dict[str, object], status_code: int = 200) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """失敗ジョブの偽レスポンスを返す。"""
        calls.append((method, url))
        if method == "POST" and url.endswith("/api/jobs"):
            return Response({"job_id": "job-1", "status": "queued"})
        if method == "GET" and url.endswith("/api/jobs/job-1"):
            return Response({"job_id": "job-1", "status": "failed", "error": "失敗しました"})
        if method == "POST" and url.endswith("/api/jobs/job-1/deliver"):
            return Response({"job_id": "job-1", "status": "failed_delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    try:
        list(client.ask_stream("やって"))
    except RuntimeError as exc:
        assert "失敗しました" in str(exc)
    else:
        raise AssertionError("RuntimeError が発生しませんでした")
    assert calls[-1][1].endswith("/api/jobs/job-1/deliver")


def test_runner_agent_client_lists_and_marks_undelivered(monkeypatch, tmp_path):
    """未配信ジョブ一覧の取得と配信済み更新ができる。"""
    calls: list[tuple[str, str]] = []

    class Response:
        def __init__(self, payload: dict[str, object], status_code: int = 200) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **_kwargs: object) -> Response:
        """未配信ジョブAPIの偽レスポンスを返す。"""
        calls.append((method, url))
        if method == "POST" and url.endswith("/api/jobs/claim"):
            return Response({"jobs": [{"job_id": "job-2", "status": "completed"}]})
        if method == "POST" and url.endswith("/api/jobs/job-2/deliver"):
            return Response({"job_id": "job-2", "status": "delivered"})
        raise AssertionError(url)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    client = RunnerAgentClient(_settings(tmp_path))

    assert client.list_undelivered() == [{"job_id": "job-2", "status": "completed"}]
    client.mark_delivered("job-2")

    assert calls[-1][1].endswith("/api/jobs/job-2/deliver")


def test_runner_agent_client_switches_and_resets_current_slot(monkeypatch, tmp_path):
    """Runnerクライアントがスロット切替と現在スロットのリセットを行える。"""
    calls: list[tuple[str, str, dict[str, object]]] = []

    class Response:
        def __init__(self, payload: dict[str, object]) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = 200
            self.text = str(payload)

        def json(self) -> dict[str, object]:
            """JSONレスポンスを返す。"""
            return self._payload

    def fake_request(method: str, url: str, **kwargs: object) -> Response:
        """スロットリセットAPIの偽レスポンスを返す。"""
        calls.append((method, url, kwargs))
        return Response({"ok": True})

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", fake_request)
    settings = Settings(
        **{
            **_settings(tmp_path).__dict__,
            "agent_slots": (
                AgentSlot("作業", "codex", "/tmp/a"),
                AgentSlot("除外", "claude", "/tmp/c", ptt_cycle=False),
                AgentSlot("調査", "hermes", "/tmp/b"),
            ),
        }
    )
    client = RunnerAgentClient(settings)

    assert client.current_name == "作業"
    assert client.current_provider == "codex"
    assert client.next_slot() == "調査"
    assert client.current_provider == "hermes"
    assert client.select_slot("作業", "codex") == "作業"
    assert client.current_provider == "codex"
    client.select_slot("調査", "hermes")
    client.reset_current()

    assert calls[-1][1].endswith("/api/slots/reset")
    assert calls[-1][2]["json"] == {"slot_name": "調査", "provider": "hermes"}


def test_runner_agent_client_validates_settings(tmp_path):
    """Runner接続設定の不足を起動時に検出する。"""
    missing_url = Settings(**{**_settings(tmp_path).__dict__, "agent_runner_url": ""})
    try:
        RunnerAgentClient(missing_url)
    except ValueError as exc:
        assert "URL" in str(exc)
    else:
        raise AssertionError("ValueError が発生しませんでした")

    missing_slots = Settings(**{**_settings(tmp_path).__dict__, "agent_slots": ()})
    try:
        RunnerAgentClient(missing_slots)
    except ValueError as exc:
        assert "スロット" in str(exc)
    else:
        raise AssertionError("ValueError が発生しませんでした")


def test_runner_agent_client_rejects_bad_api_response(monkeypatch, tmp_path):
    """Runner APIのHTTPエラーとJSON形式不正を検出する。"""

    class Response:
        def __init__(self, payload: object, status_code: int = 200) -> None:
            """偽HTTPレスポンスを作る。"""
            self._payload = payload
            self.status_code = status_code
            self.text = str(payload)

        def json(self) -> object:
            """JSONレスポンスを返す。"""
            return self._payload

    def http_error_request(*_args: object, **_kwargs: object) -> Response:
        """HTTPエラーを返す。"""
        return Response({"error": "bad"}, status_code=500)

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", http_error_request)
    client = RunnerAgentClient(_settings(tmp_path))
    try:
        client.list_undelivered()
    except RuntimeError as exc:
        assert "500" in str(exc)
    else:
        raise AssertionError("RuntimeError が発生しませんでした")

    def list_response_request(*_args: object, **_kwargs: object) -> Response:
        """dictではないJSONを返す。"""
        return Response(["bad"])

    monkeypatch.setattr("argos.services.agent.runner.client.requests.request", list_response_request)
    try:
        client.list_undelivered()
    except RuntimeError as exc:
        assert "レスポンス形式" in str(exc)
    else:
        raise AssertionError("RuntimeError が発生しませんでした")


def test_agent_runner_server_handles_job_lifecycle(tmp_path):
    """Runner HTTP APIでジョブ作成、取得、配信済み更新ができる。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())
    api = AgentRunnerServer(runner, token="token")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), api._build_handler())
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    headers = {"Authorization": "Bearer token"}
    try:
        unauthorized = requests.get(f"{base_url}/api/jobs", timeout=2)
        assert unauthorized.status_code == 401

        created = requests.post(
            f"{base_url}/api/jobs",
            json={
                "slot_name": "作業",
                "provider": "codex",
                "prompt": "こんにちは",
                "response_target": "terminal",
            },
            headers=headers,
            timeout=2,
        )
        assert created.status_code == 202
        job_id = created.json()["job_id"]

        for _ in range(20):
            current = requests.get(f"{base_url}/api/jobs/{job_id}", headers=headers, timeout=2)
            if current.json()["status"] == "completed":
                break
            time.sleep(0.05)

        current_payload = current.json()
        assert current_payload["result"] == "応答:こんにちは"
        assert current_payload["response_target"] == "terminal"

        pending = requests.get(f"{base_url}/api/jobs", headers=headers, timeout=2)
        assert pending.json()["jobs"][0]["job_id"] == job_id

        delivered = requests.post(f"{base_url}/api/jobs/{job_id}/deliver", headers=headers, timeout=2)
        assert delivered.status_code == 200
        assert delivered.json()["status"] == "delivered"
    finally:
        httpd.shutdown()
        thread.join(timeout=2)


def test_agent_runner_server_rejects_bad_request_body(tmp_path):
    """サイズ超過や不正JSONのリクエストは400で拒否する。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())
    api = AgentRunnerServer(runner, token="token")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), api._build_handler())
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    headers = {"Authorization": "Bearer token"}
    try:
        oversized = requests.post(
            f"{base_url}/api/jobs",
            data=b"x" * (1024 * 1024 + 1),
            headers={**headers, "Content-Type": "application/json"},
            timeout=5,
        )
        assert oversized.status_code == 400

        broken = requests.post(
            f"{base_url}/api/jobs",
            data=b"{not-json",
            headers={**headers, "Content-Type": "application/json"},
            timeout=2,
        )
        assert broken.status_code == 400
    finally:
        httpd.shutdown()
        thread.join(timeout=2)


def _saved_job(store, job_id, *, status, delivered, age_seconds, now):
    """指定した状態と経過時間のジョブを、記録置き場へ直接書く。"""
    import json as _json

    job_dir = store._jobs_dir / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "output.txt").write_text("返事", encoding="utf-8")
    data = {
        "job_id": job_id,
        "slot_name": "Codex",
        "provider": "codex",
        "cwd": "/tmp",
        "status": status,
        "prompt_path": str(job_dir / "prompt.txt"),
        "output_path": str(job_dir / "output.txt"),
        "result_path": str(job_dir / "result.txt"),
        "error_path": str(job_dir / "error.txt"),
        "created_at": now - age_seconds,
        "updated_at": now - age_seconds,
        "delivered_to_argos": delivered,
        "delivered_at": (now - age_seconds) if delivered else None,
    }
    (job_dir / "job.json").write_text(_json.dumps(data), encoding="utf-8")
    return job_dir


def test_prune_delivered_removes_only_old_delivered_jobs(tmp_path):
    """届け終わって日数がたったジョブだけを消す。実行中・未配信・新しいもの・読めないものは残す。"""
    store = AgentJobStore(tmp_path / "runner")
    now = 1_000_000.0
    week = 7 * 86400
    _saved_job(store, "old-delivered", status="delivered", delivered=True, age_seconds=week + 1, now=now)
    _saved_job(store, "old-failed", status="failed_delivered", delivered=True, age_seconds=week * 2, now=now)
    _saved_job(store, "new-delivered", status="delivered", delivered=True, age_seconds=60, now=now)
    _saved_job(store, "old-undelivered", status="completed", delivered=False, age_seconds=week * 3, now=now)
    _saved_job(store, "old-running", status="running", delivered=True, age_seconds=week * 3, now=now)
    broken = store._jobs_dir / "broken"
    broken.mkdir()
    (broken / "job.json").write_text("壊れた", encoding="utf-8")

    assert store.prune_delivered(week, now=now) == ["old-delivered", "old-failed"]
    assert sorted(path.name for path in store._jobs_dir.iterdir()) == [
        "broken",
        "new-delivered",
        "old-running",
        "old-undelivered",
    ]


def test_prune_delivered_without_jobs_dir_and_undeletable(tmp_path, monkeypatch):
    """記録置き場がなければ何もしない。消せないジョブは残して続ける。"""
    import shutil as _shutil

    store = AgentJobStore(tmp_path / "runner")
    assert store.prune_delivered(1) == []
    now = 1_000_000.0
    _saved_job(store, "a", status="delivered", delivered=True, age_seconds=100, now=now)
    _saved_job(store, "b", status="delivered", delivered=True, age_seconds=100, now=now)
    original = _shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if path.name == "a":
            raise OSError("busy")
        return original(path, *args, **kwargs)

    monkeypatch.setattr("argos.services.agent.runner.job_store.shutil.rmtree", rmtree)
    assert store.prune_delivered(10, now=now) == ["b"]
    assert (store._jobs_dir / "a").exists()


def test_runner_prunes_by_retention_days(tmp_path):
    """設定の日数でジョブを消し、0以下なら消さない。"""
    import time as _time

    store = AgentJobStore(tmp_path / "runner")
    _saved_job(store, "old", status="delivered", delivered=True, age_seconds=8 * 86400, now=_time.time())
    settings = _settings(tmp_path)
    off = AgentRunner(replace(settings, agent_runner_job_retention_days=0), store, client_factory=lambda _s, _slot: FakeAgentClient())
    assert off.prune_jobs() == []
    runner = AgentRunner(settings, store, client_factory=lambda _s, _slot: FakeAgentClient())
    assert runner.prune_jobs() == ["old"]
    assert runner.prune_jobs() == []


def test_job_pruning_thread_runs_now_and_stops(tmp_path):
    """削除のスレッドは、すぐに1回動き、止める合図で終わる。失敗しても止まらない。"""
    import threading as _threading

    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _s, _slot: FakeAgentClient())
    calls = []
    stop = _threading.Event()

    def prune():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("想定外")
        stop.set()
        return []

    runner.prune_jobs = prune
    thread = runner.start_job_pruning(interval_seconds=0.01, stop=stop)
    thread.join(2)
    assert not thread.is_alive()
    assert len(calls) == 2


class _RoutesRunner:
    """経路の振り分けだけを確かめるための Runner の代わり。"""

    def __init__(self, job=None, error=None):
        self.job = job
        self.error = error
        self.reset = []

    def get_job(self, job_id, owner):
        return self.job

    def mark_delivered(self, job_id, owner):
        return self.job

    def claim_undelivered(self, owner):
        return []

    def start_job(self, *args):
        raise self.error

    def reset_slot(self, name, provider):
        self.reset.append((name, provider))


def test_runner_routes_report_missing_paths_jobs_and_owner():
    """知らないパス・見つからないジョブ・持ち主のない受け取りを、それぞれの状態で返す。"""
    from http import HTTPStatus

    from argos.services.agent.runner.server import _RunnerRoutes

    routes = _RunnerRoutes(_RoutesRunner())

    assert routes.get("/other", "")[1] == HTTPStatus.NOT_FOUND
    assert routes.get("/api/jobs/abc", "me")[1] == HTTPStatus.CONFLICT
    assert routes.post("/other", "", dict)[1] == HTTPStatus.NOT_FOUND
    assert routes.post("/api/jobs/abc/deliver", "me", dict)[1] == HTTPStatus.CONFLICT
    assert routes.post("/api/jobs/claim", "", dict) == ({"error": "delivery owner is required"}, HTTPStatus.BAD_REQUEST)


def test_runner_routes_turn_bad_requests_into_400():
    """中身の読み取りやジョブの作成で入力エラーになったら、400 で理由を返す。"""
    from http import HTTPStatus

    from argos.services.agent.runner.server import _RunnerRoutes

    def broken_body():
        raise ValueError("JSONが壊れています")

    routes = _RunnerRoutes(_RoutesRunner(error=ValueError("slot_name が必要です")))

    assert routes.post("/api/jobs", "", dict) == ({"error": "slot_name が必要です"}, HTTPStatus.BAD_REQUEST)
    assert routes.post("/api/slots/reset", "", broken_body) == ({"error": "JSONが壊れています"}, HTTPStatus.BAD_REQUEST)


def test_runner_routes_claim_reset_and_busy_slot():
    """受け取り・スロットのリセット・使用中のスロットへの依頼を、それぞれの応答にする。"""
    from http import HTTPStatus
    from types import SimpleNamespace

    from argos.services.agent.runner.agent_runner import AgentSlotBusyError
    from argos.services.agent.runner.server import _RunnerRoutes

    busy = AgentSlotBusyError.__new__(AgentSlotBusyError)
    busy.job = SimpleNamespace(job_id="job-1")
    runner = _RoutesRunner(error=busy)
    routes = _RunnerRoutes(runner)

    assert routes.post("/api/jobs/claim", "me", dict) == ({"jobs": []}, HTTPStatus.OK)
    assert routes.post("/api/slots/reset", "", lambda: {"slot_name": "A", "provider": "claude"}) == ({"ok": True}, HTTPStatus.OK)
    assert runner.reset == [("A", "claude")]
    payload, status = routes.post("/api/jobs", "", dict)
    assert status == HTTPStatus.CONFLICT and payload["active_job_id"] == "job-1"


class _FailingAgentClient:
    """呼ぶと必ず失敗するエージェント。"""

    def ask_stream(self, _prompt: str):
        """失敗を起こす。"""
        raise RuntimeError("agent down")


def _wait_status(store: AgentJobStore, job_id: str, statuses: set[str]) -> str:
    """ジョブが指定の状態になるまで少し待ち、その状態を返す。"""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = store.load(job_id)
        if job is not None and job.status in statuses:
            return job.status
        time.sleep(0.02)
    raise AssertionError(f"ジョブが {statuses} になりません: {job_id}")


def test_job_store_rejects_broken_and_unowned_jobs(tmp_path):
    """形の壊れたジョブは読まず、持ち主のない配信の取得や、知らないジョブの配信済みは断る。"""
    store = AgentJobStore(tmp_path / "runner")
    job = store.create(AgentSlot("作業", "codex", str(tmp_path)), "発話")
    assert store.claim(job.job_id, "") is None
    assert store.mark_delivered("missing") is None
    assert store.find_active("ほか", "codex") is None
    job_json = Path(job.prompt_path).parent / "job.json"
    job_json.write_text(json.dumps({"unexpected": 1}), encoding="utf-8")
    assert store.load(job.job_id) is None


def test_job_store_marks_failed_job_delivered_and_skips_delivered_claim(tmp_path):
    """失敗したジョブを届けたら失敗配信済みにし、届けたジョブの配信は取らせない。"""
    store = AgentJobStore(tmp_path / "runner")
    job = store.create(AgentSlot("作業", "codex", str(tmp_path)), "発話")
    job.status = "failed"
    store.save(job)
    delivered = store.mark_delivered(job.job_id)
    assert delivered is not None
    assert delivered.status == "failed_delivered"
    assert store.claim(job.job_id, "foreground") is None


def test_interrupted_job_is_failed_even_if_error_file_cannot_be_written(tmp_path):
    """再起動で中断したジョブは、エラーの説明を書けなくても失敗にする。"""
    store = AgentJobStore(tmp_path / "runner")
    job = store.create(AgentSlot("作業", "codex", str(tmp_path)), "発話")
    job.status = "running"
    job.error_path = str(tmp_path / "missing-dir" / "error.txt")
    store.save(job)
    (failed,) = store.mark_interrupted_active_jobs_failed()
    assert failed.status == "failed"


def test_runner_rejects_unknown_slot_target_and_reset(tmp_path):
    """知らないスロット・知らない応答先への依頼と、知らないスロットのリセットは断る。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())
    with pytest.raises(ValueError, match="未定義のスロット"):
        runner.start_job("ほか", "codex", "発話")
    with pytest.raises(ValueError, match="未対応の応答先"):
        runner.start_job("作業", "codex", "発話", response_target="phone")
    with pytest.raises(ValueError, match="未定義のスロット"):
        runner.reset_slot("ほか", "codex")
    assert runner.claim_undelivered("foreground") == []
    assert runner.list_undelivered() == []
    assert runner.get_job("missing", "foreground") is None


def test_runner_records_agent_failure(tmp_path):
    """エージェントが失敗したら、ジョブを失敗にして理由を残す。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: _FailingAgentClient())
    job = runner.start_job("作業", "codex", "発話")
    assert _wait_status(store, job.job_id, {"failed"}) == "failed"
    assert Path(job.error_path).read_text(encoding="utf-8") == "agent down"


def test_runner_starts_reply_collection(tmp_path, monkeypatch):
    """回答の回収は、フック台帳の回収係に任せる。"""
    started: list[object] = []

    class _Collector:
        """開始を記録する回収係。"""

        def __init__(self, _settings, _store) -> None:
            """設定とジョブの保存先を受け取る。"""

        def start(self, stop):
            """開始を記録する。"""
            started.append(stop)
            return "thread"

    monkeypatch.setattr("argos.services.agent.tmux.reply_collector.TmuxReplyCollector", _Collector)
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: FakeAgentClient())
    stop = Event()
    assert runner.start_reply_collection(stop) == "thread"
    assert started == [stop]


def test_runner_server_without_token_serves_and_stops(tmp_path):
    """トークンなしでも動き、止めるとサーバーが終わる。止める前に止めても何もしない。"""
    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: _FailingAgentClient())
    server = AgentRunnerServer(runner)
    server.stop()
    thread = Thread(target=server.serve_forever, args=("127.0.0.1", 0), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while server._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    port = server._server.server_address[1]
    job = requests.post(
        f"http://127.0.0.1:{port}/api/jobs", json={"slot_name": "作業", "provider": "codex", "prompt": "発話"}, timeout=5
    ).json()
    _wait_status(store, job["job_id"], {"failed"})
    payload = requests.get(f"http://127.0.0.1:{port}/api/jobs/{job['job_id']}", timeout=5).json()
    server.stop()
    thread.join(timeout=5)
    assert payload["error"] == "agent down"


def test_runner_passes_response_target_to_tmux_client(tmp_path, monkeypatch):
    """tmux で動く Claude には、回答をどこへ返すかを伝えてから聞く。"""
    from argos.services.agent.tmux import claude_client as claude_tmux_client

    targets: list[str] = []

    class _TmuxClient(claude_tmux_client.ClaudeTmuxClient):
        """応答先を記録し、決まった返事をする tmux の Claude。"""

        def __init__(self) -> None:
            """何も準備しない。"""

        def set_response_target(self, target: str) -> None:
            """応答先を記録する。"""
            targets.append(target)

        def ask_stream(self, _prompt: str):
            """決まった返事を返す。"""
            yield "了解"

    store = AgentJobStore(tmp_path / "runner")
    runner = AgentRunner(_settings(tmp_path), store, client_factory=lambda _settings, _slot: _TmuxClient())
    job = runner.start_job("作業", "codex", "発話", response_target="terminal")
    assert _wait_status(store, job.job_id, {"completed"}) == "completed"
    assert targets == ["terminal"]
