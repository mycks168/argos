"""Runner のジョブ（受け付け・結果・配信の状態）を、ジョブごとのフォルダに保存して読み出す。"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from argos.config.agent_slot import AgentSlot
from argos.services.agent.background.answers import BackgroundAnswer
from argos.services.agent.background.text import background_text
from argos.services.agent.tmux.claude_session import write_private_json

log = logging.getLogger(__name__)


DELIVERY_LEASE_SECONDS = 30.0


@dataclass
class AgentJob:
    """Runnerが管理するエージェント実行ジョブ。"""

    job_id: str
    slot_name: str
    provider: str
    cwd: str
    status: str
    prompt_path: str
    output_path: str
    error_path: str
    result_path: str
    created_at: float
    updated_at: float
    model: str = ""
    response_target: str = "local"
    delivered_to_argos: bool = False
    delivered_at: float | None = None
    delivery_owner: str = ""
    delivery_lease_until: float | None = None
    session_id: str = ""


class AgentJobStore:
    """ジョブ台帳と入出力ファイルを永続化する。"""

    def __init__(self, state_dir: Path) -> None:
        """保存先ディレクトリを初期化する。"""
        self._state_dir = state_dir.expanduser()
        self._jobs_dir = self._state_dir / "jobs"
        self._lock = threading.RLock()

    def create(
        self,
        slot: AgentSlot,
        prompt: str,
        response_target: str = "local",
        delivery_owner: str = "",
    ) -> AgentJob:
        """新しいジョブを作成し、プロンプトを保存する。"""
        now = time.time()
        job_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + uuid.uuid4().hex[:8]
        job_dir = self._jobs_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = job_dir / "prompt.txt"
        output_path = job_dir / "output.txt"
        error_path = job_dir / "error.txt"
        result_path = job_dir / "result.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        job = AgentJob(
            job_id=job_id,
            slot_name=slot.name,
            provider=slot.provider,
            cwd=slot.cwd,
            status="queued",
            prompt_path=str(prompt_path),
            output_path=str(output_path),
            error_path=str(error_path),
            result_path=str(result_path),
            created_at=now,
            updated_at=now,
            model=slot.model,
            response_target=response_target,
            delivery_owner=delivery_owner,
            delivery_lease_until=now + DELIVERY_LEASE_SECONDS if delivery_owner else None,
        )
        self.save(job)
        return job

    def save(self, job: AgentJob) -> None:
        """ジョブ状態をJSONへ保存する。"""
        with self._lock:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            job_dir = self._jobs_dir / job.job_id
            job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            job.updated_at = time.time()
            path = job_dir / "job.json"
            write_private_json(path, json.dumps(asdict(job), ensure_ascii=False, indent=2))

    def accept_reply(self, slot: AgentSlot, answer: BackgroundAnswer) -> None:
        """生成済み回答だけを完了ジョブへ保存し、エージェントを再実行しない。"""
        with self._lock:
            if self.load(answer.event_id) is not None:
                return
            directory = self._jobs_dir / answer.event_id
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            text = background_text(answer.text, answer.agent_type)
            for name, content in (("prompt", ""), ("output", text), ("result", text)):
                write_private_json(directory / f"{name}.txt", content)
            now = time.time()
            job = AgentJob(job_id=answer.event_id, slot_name=slot.name, provider=slot.provider,
                cwd=slot.cwd, status="completed", prompt_path=str(directory / "prompt.txt"),
                output_path=str(directory / "output.txt"), error_path=str(directory / "error.txt"),
                result_path=str(directory / "result.txt"), created_at=now, updated_at=now, model=slot.model,
                response_target="background_local" if answer.response_target == "local" else "background",
                session_id=answer.generation)
            write_private_json(directory / "job.json", json.dumps(asdict(job), ensure_ascii=False))

    def prune_delivered(self, max_age_seconds: float, now: float | None = None) -> list[str]:
        """ARGOSへ届け終わってから max_age_seconds 以上たったジョブを消し、消したジョブIDを返す。

        届け終わった記録は、どこからも読まれない（会話の履歴はARGOS本体が別に保存する）。
        実行中・未配信のジョブと、状態を読めないディレクトリには触らない。
        """
        if not self._jobs_dir.exists():
            return []
        cutoff = (time.time() if now is None else now) - max_age_seconds
        removed: list[str] = []
        with self._lock:
            for path in sorted(self._jobs_dir.glob("*/job.json")):
                job = self.load(path.parent.name)
                if job is None or not job.delivered_to_argos or job.status in {"queued", "running"}:
                    continue
                if (job.delivered_at or job.updated_at) > cutoff:
                    continue
                try:
                    shutil.rmtree(path.parent)
                except OSError:
                    log.exception("古いジョブを削除できませんでした: %s", job.job_id)
                    continue
                removed.append(job.job_id)
        return removed

    def load(self, job_id: str) -> AgentJob | None:
        """ジョブIDから状態を読み込む。"""
        path = self._jobs_dir / job_id / "job.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        try:
            return AgentJob(**data)
        except TypeError:
            log.warning("ジョブ状態JSONの形式が不正です: %s", path)
            return None

    def claim(self, job_id: str, owner: str) -> AgentJob | None:
        """ジョブの配信権を期限付きで取得または更新する。"""
        if not owner:
            return None
        with self._lock:
            job = self.load(job_id)
            if job is None or job.delivered_to_argos:
                return None
            now = time.time()
            if job.delivery_owner and job.delivery_owner != owner and (job.delivery_lease_until or 0) > now:
                return None
            job.delivery_owner = owner
            job.delivery_lease_until = now + DELIVERY_LEASE_SECONDS
            self.save(job)
            return job

    def claim_undelivered(self, owner: str) -> list[AgentJob]:
        """期限切れの未配信ジョブを呼び出し元へ原子的に割り当てる。"""
        with self._lock:
            claimed: list[AgentJob] = []
            for job in self.list_undelivered():
                current = self.claim(job.job_id, owner)
                if current is not None:
                    claimed.append(current)
            return claimed

    def mark_delivered(self, job_id: str, owner: str = "") -> AgentJob | None:
        """ジョブをARGOSへ配信済みにする。"""
        with self._lock:
            job = self.load(job_id)
            if job is None:
                return None
            now = time.time()
            if owner and job.delivery_owner != owner and (job.delivery_lease_until or 0) > now:
                return None
            job.delivered_to_argos = True
            job.delivered_at = now
            job.delivery_owner = ""
            job.delivery_lease_until = None
            if job.status == "completed":
                job.status = "delivered"
            elif job.status == "failed":
                job.status = "failed_delivered"
            self.save(job)
            return job

    def list_undelivered(self) -> list[AgentJob]:
        """完了済みでARGOSへ未配信のジョブ一覧を返す。"""
        if not self._jobs_dir.exists():
            return []
        jobs: list[AgentJob] = []
        for path in self._jobs_dir.glob("*/job.json"):
            job = self.load(path.parent.name)
            lease_expired = job and (
                not job.delivery_owner or (job.delivery_lease_until or 0) <= time.time()
            )
            if job and job.status in {"completed", "failed"} and not job.delivered_to_argos and lease_expired:
                jobs.append(job)
        return sorted(jobs, key=lambda item: item.created_at)

    def find_active(self, slot_name: str, provider: str, active_job_ids: set[str] | None = None) -> AgentJob | None:
        """指定スロットで現在プロセスが実行中のジョブを返す。"""
        if not self._jobs_dir.exists():
            return None
        candidates: list[AgentJob] = []
        for path in self._jobs_dir.glob("*/job.json"):
            job = self.load(path.parent.name)
            if (
                job
                and job.slot_name == slot_name
                and job.provider == provider
                and job.status in {"queued", "running"}
                and (active_job_ids is None or job.job_id in active_job_ids)
            ):
                candidates.append(job)
        if not candidates:
            return None
        return sorted(candidates, key=lambda item: item.created_at)[-1]

    def mark_interrupted_active_jobs_failed(self) -> list[AgentJob]:
        """Runner再起動で実行スレッドを失ったジョブを失敗扱いにする。"""
        if not self._jobs_dir.exists():
            return []
        failed: list[AgentJob] = []
        for path in self._jobs_dir.glob("*/job.json"):
            job = self.load(path.parent.name)
            if job is None or job.status not in {"queued", "running"}:
                continue
            message = "Agent Runnerが再起動したため、未完了ジョブを失敗扱いにしました。"
            try:
                Path(job.error_path).write_text(message, encoding="utf-8")
            except OSError:
                log.exception("中断ジョブのエラー保存に失敗しました: %s", job.job_id)
            job.status = "failed"
            self.save(job)
            failed.append(job)
        return failed
