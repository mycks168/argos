"""Agent Runner HTTP APIを使うエージェントクライアント。"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

import requests

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.services.agent.slot_selection import find_slot_index, next_cycle_index
from argos.value_types.json_types import JsonObject

# ジョブの状態を問い合わせる間隔と、失敗したときに問い合わせ直すまでの秒数
JOB_POLL_INTERVAL_SECONDS = 0.2
POLL_RETRY_SECONDS = 0.5
# 問い合わせが続けてこの回数を超えて失敗したら諦める
MAX_POLL_ERRORS = 10


class RunnerSlotBusyError(RuntimeError):
    """Runner側で現在スロットが処理中だった場合のエラー。"""


class RunnerAgentClient:
    """ARGOS本体からAgent Runnerへジョブを依頼するクライアント。"""

    def __init__(self, settings: Settings) -> None:
        """設定からRunner接続情報とスロットを初期化する。"""
        if not settings.agent_runner.url.strip():
            raise ValueError("ARGOS_AGENT_RUNNER_URL が未設定です")
        self._settings = settings
        self._base_url = settings.agent_runner.url.rstrip("/")
        self._token = settings.agent_runner.token
        self._slots = settings.agent.slots
        if not self._slots:
            raise ValueError("エージェントスロットが設定されていません")
        self._index = 0
        self._active_job_ids: set[str] = set()
        self._delivery_owner = uuid.uuid4().hex
        self._request_context = threading.local()

    @property
    def current_name(self) -> str:
        """現在の会話スロット名を返す。"""
        return self._slots[self._index].name

    @property
    def current_provider(self) -> str:
        """現在の会話スロットのprovider名を返す。"""
        return self._slots[self._index].provider

    @property
    def current_model(self) -> str:
        """現在の会話スロットで指定するモデルを返す。"""
        return resolve_agent_slot_model(self._settings, self._slots[self._index])

    def next_slot(self) -> str:
        """次の会話スロットへ切り替え、名前を返す。"""
        self._index = next_cycle_index(self._slots, self._index)
        return self.current_name

    def select_slot(self, name: str, provider: str) -> str:
        """名前とproviderが一致する会話スロットへ切り替える。"""
        index = find_slot_index(self._slots, name, provider)
        if index is None:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        self._index = index
        return self.current_name

    def reset_current(self) -> None:
        """現在スロットの保存済みセッションをRunner側で削除する。"""
        slot = self._slots[self._index]
        self._request("POST", "/api/slots/reset", json={"slot_name": slot.name, "provider": slot.provider})

    def ask(self, prompt: str) -> str:
        """現在スロットへプロンプトを送り、最終応答を返す。"""
        return "".join(self.ask_stream(prompt))

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """Runnerにジョブを作成し、出力の差分をポーリングしながら返す。"""
        slot = self._slots[self._index]
        yield from self._ask_slot_stream(slot, prompt)

    def ask_slot_stream(self, name: str, provider: str, prompt: str) -> Iterable[str]:
        """選択中スロットを変えず、指定スロットのRunnerジョブを開始する。"""
        for slot in self._slots:
            if slot.name == name and slot.provider == provider:
                yield from self._ask_slot_stream(slot, prompt)
                return
        raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")

    def _ask_slot_stream(self, slot: AgentSlot, prompt: str) -> Iterable[str]:
        """指定スロットのRunner出力を差分として返す。"""
        response_target = str(getattr(self._request_context, "response_target", "local"))
        terminal_completion = getattr(self._request_context, "terminal_completion", None)
        job = self._request(
            "POST",
            "/api/jobs",
            json={
                "slot_name": slot.name,
                "provider": slot.provider,
                "prompt": prompt,
                "response_target": response_target,
            },
        )
        job_id = str(job["job_id"])
        self._active_job_ids.add(job_id)
        try:
            yield from self._follow_job(job_id, response_target, terminal_completion)
        finally:
            self._active_job_ids.discard(job_id)

    def _follow_job(
        self, job_id: str, response_target: str, terminal_completion: Callable[[str], None] | None
    ) -> Iterator[str]:
        """ジョブが終わるまで状態を問い合わせ、出力の増えた分を返す。失敗したら例外にする。"""
        emitted = ""
        while True:
            state = self._poll_job(job_id)
            # Runner側で逐次flushされているoutputを読み、増えた分だけ返す。
            output = str(state.get("output", ""))
            if len(output) > len(emitted):
                yield output[len(emitted):]
                emitted = output
            status = str(state.get("status", ""))
            if status in {"completed", "delivered"}:
                result = str(state.get("result", ""))
                if len(result) > len(emitted):
                    yield result[len(emitted):]
                self._finish_job(job_id, response_target, terminal_completion)
                return
            if status in {"failed", "failed_delivered"}:
                error = str(state.get("error", "")).strip() or "Agent Runnerジョブに失敗しました"
                self._request("POST", f"/api/jobs/{job_id}/deliver", json={})
                raise RuntimeError(error)
            time.sleep(JOB_POLL_INTERVAL_SECONDS)

    def _poll_job(self, job_id: str) -> dict[str, object]:
        """ジョブの状態を問い合わせる。続けて MAX_POLL_ERRORS 回を超えて失敗したら諦める。

        Raspberry Pi側の一時的な負荷などでポーリングが1回失敗しても、
        ジョブ自体はサーバー側のスレッドで動き続けているので即座には諦めない。
        """
        failures = 0
        while True:
            try:
                return self._request("GET", f"/api/jobs/{job_id}")
            except requests.exceptions.RequestException:
                failures += 1
                if failures > MAX_POLL_ERRORS:
                    raise
                time.sleep(POLL_RETRY_SECONDS)

    def _finish_job(self, job_id: str, response_target: str, terminal_completion: Callable[[str], None] | None) -> None:
        """終わったジョブを、端末向けなら端末の完了通知へ、そうでなければ配信済みにする。"""
        if response_target == "terminal" and callable(terminal_completion):
            terminal_completion(job_id)
        else:
            self.mark_delivered(job_id)

    @contextmanager
    def response_target(
        self,
        target: str,
        terminal_completion: Callable[[str], None] | None = None,
    ) -> Iterator[None]:
        """現在スレッドでRunnerジョブの応答先と端末完了通知先を指定する。"""
        previous = getattr(self._request_context, "response_target", "local")
        previous_completion = getattr(self._request_context, "terminal_completion", None)
        self._request_context.response_target = target
        self._request_context.terminal_completion = terminal_completion
        try:
            yield
        finally:
            self._request_context.response_target = previous
            self._request_context.terminal_completion = previous_completion

    def list_undelivered(self) -> list[dict[str, object]]:
        """現在のARGOS処理外で完了した未配信ジョブを返す。"""
        payload = self._request("POST", "/api/jobs/claim", json={})
        jobs = payload.get("jobs", [])
        if not isinstance(jobs, list):
            return []
        return [
            job
            for job in jobs
            if isinstance(job, dict) and str(job.get("job_id", "")) not in self._active_job_ids
        ]

    def mark_delivered(self, job_id: str) -> None:
        """指定ジョブを配信済みにする。"""
        self._request("POST", f"/api/jobs/{job_id}/deliver", json={})
        self._active_job_ids.discard(job_id)

    def load_current_history(self) -> list[dict[str, object]]:
        """リモート仮想スロットの会話履歴を接続先Argosから取得する。"""
        slot = self._slots[self._index]
        if slot.slot_type != "remote":
            return []
        from argos.services.agent.remote_argos import RemoteArgosClient

        return RemoteArgosClient(self._settings, slot).load_current_history()

    def _request(self, method: str, path: str, *, json: JsonObject | None = None) -> dict[str, object]:
        """Runner APIへHTTPリクエストを送る。"""
        headers = {"X-Argos-Delivery-Owner": self._delivery_owner}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        response = requests.request(method, f"{self._base_url}{path}", headers=headers, timeout=5, json=json)
        if response.status_code == 409:
            try:
                data = response.json()
            except ValueError:
                data = {}
            message = str(data.get("error", "") if isinstance(data, dict) else "").strip()
            raise RunnerSlotBusyError(message or "現在のスロットは応答処理中です")
        if response.status_code >= 400:
            raise RuntimeError(f"Agent Runner APIエラー {response.status_code}: {response.text[:500]}")
        data = response.json()
        if not isinstance(data, dict):
            raise RuntimeError("Agent Runner APIのレスポンス形式が不正です")
        return data
