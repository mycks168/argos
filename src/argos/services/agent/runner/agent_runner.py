"""エージェント実行をARGOS本体から分離するRunner。"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

from argos.config.agent_slot import AgentSlot, runtime_slot_key
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.services.agent.client import ProviderClient, create_provider_client
from argos.services.agent.runner.job_store import AgentJob, AgentJobStore

log = logging.getLogger(__name__)


class AgentSlotBusyError(RuntimeError):
    """同一スロットで別ジョブが実行中の場合のエラー。"""

    def __init__(self, job: AgentJob) -> None:
        """実行中ジョブを保持してエラーメッセージを作る。"""
        self.job = job
        super().__init__(f"スロット {job.slot_name} は既に応答処理中です: job_id={job.job_id}")


class AgentRunner:
    """ジョブを受け付けて別スレッドでエージェントを実行する。"""

    def __init__(
        self,
        settings: Settings,
        store: AgentJobStore,
        client_factory: Callable[[Settings, AgentSlot], ProviderClient] = create_provider_client,
    ) -> None:
        """設定、ジョブストア、providerクライアント作成関数を保持する。"""
        self._settings = settings
        self._store = store
        self._client_factory = client_factory
        self._slots = {_slot_key(slot): slot for slot in settings.agent.slots}
        self._active_job_ids: set[str] = set()
        recovered = self._store.mark_interrupted_active_jobs_failed()
        if recovered:
            log.warning("Runner再起動で中断されたジョブを失敗扱いにしました: count=%s", len(recovered))

    def prune_jobs(self) -> list[str]:
        """設定の日数より前に届け終わったジョブを消す。日数が0以下なら消さない。"""
        days = self._settings.agent_runner.job_retention_days
        if days <= 0:
            return []
        removed = self._store.prune_delivered(days * 86400)
        if removed:
            log.info("届け終わった古いジョブを削除しました: count=%s", len(removed))
        return removed

    def start_reply_collection(self, stop: threading.Event | None = None) -> threading.Thread:
        """既存の未配信APIで届ける回答を、フック台帳から定期回収する。"""
        from argos.services.agent.tmux.reply_collector import TmuxReplyCollector

        return TmuxReplyCollector(self._settings, self._store).start(stop)

    def start_job_pruning(self, interval_seconds: float = 3600.0, stop: threading.Event | None = None) -> threading.Thread:
        """古いジョブの削除を、すぐに1回と、そのあと interval_seconds ごとに行うスレッドを開始する。"""
        stop_event = stop or threading.Event()

        def loop() -> None:
            while True:
                try:
                    self.prune_jobs()
                except Exception:  # noqa: BLE001 - 削除の失敗で、Runnerを止めない
                    log.exception("古いジョブの削除に失敗しました")
                if stop_event.wait(interval_seconds):
                    return

        thread = threading.Thread(target=loop, name="agent-job-pruning", daemon=True)
        thread.start()
        return thread

    def start_job(
        self,
        slot_name: str,
        provider: str,
        prompt: str,
        response_target: str = "local",
        delivery_owner: str = "",
    ) -> AgentJob:
        """指定スロットのジョブを開始する。

        同一スロットでこのRunnerプロセスが実行中のジョブがある場合は409相当の
        エラーにする。新しい発話を既存ジョブへ吸収すると、ユーザー入力を失うため。
        """
        slot = self._slots.get(_slot_key_values(slot_name, provider))
        if slot is None:
            raise ValueError(f"未定義のスロットです: {slot_name}/{provider}")
        if response_target not in {"local", "terminal"}:
            raise ValueError(f"未対応の応答先です: {response_target}")
        existing = self._store.find_active(slot.name, slot.provider, self._active_job_ids)
        if existing is not None:
            log.warning(
                "スロット %s は既にジョブ実行中のため新規ジョブを拒否します: job_id=%s",
                slot.name,
                existing.job_id,
            )
            raise AgentSlotBusyError(existing)
        job = self._store.create(slot, prompt, response_target, delivery_owner)
        job.model = resolve_agent_slot_model(self._settings, slot)
        self._store.save(job)
        self._active_job_ids.add(job.job_id)
        thread = threading.Thread(target=self._run_job, args=(job, slot), daemon=True)
        thread.start()
        return job

    def get_job(self, job_id: str, delivery_owner: str = "") -> AgentJob | None:
        """ジョブ状態を返す。"""
        if delivery_owner:
            return self._store.claim(job_id, delivery_owner)
        return self._store.load(job_id)

    def mark_delivered(self, job_id: str, delivery_owner: str = "") -> AgentJob | None:
        """ジョブを配信済みにする。"""
        return self._store.mark_delivered(job_id, delivery_owner)

    def reset_slot(self, slot_name: str, provider: str) -> None:
        """指定スロットの保存済みセッションを削除する。"""
        slot = self._slots.get(_slot_key_values(slot_name, provider))
        if slot is None:
            raise ValueError(f"未定義のスロットです: {slot_name}/{provider}")
        client = self._client_factory(_settings_for_slot(self._settings, slot), slot)
        client.reset_current()

    def list_undelivered(self) -> list[AgentJob]:
        """未配信ジョブを返す。"""
        return self._store.list_undelivered()

    def claim_undelivered(self, delivery_owner: str) -> list[AgentJob]:
        """期限切れの未配信ジョブを呼び出し元へ割り当てる。"""
        return self._store.claim_undelivered(delivery_owner)

    def _run_job(self, job: AgentJob, slot: AgentSlot) -> None:
        """エージェントを実行し、結果をジョブディレクトリへ保存する。"""
        job.status = "running"
        self._store.save(job)
        slot_settings = _settings_for_slot(self._settings, slot)
        try:
            client = self._client_factory(slot_settings, slot)
            from argos.services.agent.tmux.claude_client import ClaudeTmuxClient

            if isinstance(client, ClaudeTmuxClient):
                client.set_response_target(job.response_target)
            chunks: list[str] = []
            with Path(job.output_path).open("w", encoding="utf-8") as output:
                for chunk in client.ask_stream(Path(job.prompt_path).read_text(encoding="utf-8")):
                    chunks.append(chunk)
                    output.write(chunk)
                    output.flush()
            result = "".join(chunks)
            Path(job.result_path).write_text(result, encoding="utf-8")
            job.status = "completed"
        except Exception as exc:
            log.exception("Agent Runnerジョブに失敗しました: %s", job.job_id)
            Path(job.error_path).write_text(str(exc), encoding="utf-8")
            job.status = "failed"
        finally:
            self._active_job_ids.discard(job.job_id)
            current = self._store.load(job.job_id)
            if current is not None:
                job.delivery_owner = current.delivery_owner
                job.delivery_lease_until = current.delivery_lease_until
            self._store.save(job)


def _settings_for_slot(settings: Settings, slot: AgentSlot) -> Settings:
    """指定スロットだけを持つ設定へ変換する。"""
    from dataclasses import replace

    return replace(settings, agent_provider=slot.provider, agent_slots=(slot,), agent_runner_url="")


def _slot_key(slot: AgentSlot) -> str:
    """スロット識別キーを返す。"""
    return _slot_key_values(slot.name, slot.provider)


def _slot_key_values(name: str, provider: str) -> str:
    """スロット名とproviderから識別キーを返す。"""
    return runtime_slot_key(name.strip(), provider.strip().lower())


