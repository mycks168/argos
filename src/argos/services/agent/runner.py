"""エージェント実行をARGOS本体から分離するRunner。"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from argos.config import AgentSlot, Settings, resolve_agent_slot_model
from argos.services.agent.background_answers import BackgroundAnswer
from argos.services.agent.background_text import background_text
from argos.services.agent.claude_tmux_session import write_private_json
from argos.services.agent.client import ProviderClient, create_provider_client
from argos.services.http_base import JsonRequestHandler, bearer_header_matches

log = logging.getLogger(__name__)
MAX_BODY_BYTES = 1024 * 1024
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
        from argos.services.agent.tmux_reply_collector import TmuxReplyCollector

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
            from argos.services.agent.claude_tmux_client import ClaudeTmuxClient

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


class AgentRunnerServer:
    """AgentRunnerをHTTP APIとして公開する。"""

    def __init__(self, runner: AgentRunner, token: str = "") -> None:
        """RunnerとBearerトークンを保持する。"""
        self._runner = runner
        self._token = token
        self._server: ThreadingHTTPServer | None = None

    def serve_forever(self, host: str, port: int) -> None:
        """HTTPサーバーを起動する。"""
        handler = self._build_handler()
        self._server = ThreadingHTTPServer((host, port), handler)
        log.info("Agent Runner 起動: http://%s:%s", host, port)
        self._server.serve_forever()

    def stop(self) -> None:
        """HTTPサーバーを停止する。"""
        if self._server is not None:
            self._server.shutdown()

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        """Runnerインスタンスを閉じ込めたリクエストハンドラーを作る。"""
        runner = self._runner
        token = self._token

        class Handler(JsonRequestHandler):
            """Agent Runner HTTPハンドラー。"""

            def do_GET(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
                """ジョブ状態や未配信ジョブを返す。"""
                if not _is_authorized(self.headers.get("Authorization", ""), token):
                    self._send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                parsed = urlparse(self.path)
                if parsed.path == "/api/jobs":
                    self._send_json({"jobs": [_job_payload(job) for job in runner.list_undelivered()]}, HTTPStatus.OK)
                    return
                prefix = "/api/jobs/"
                if parsed.path.startswith(prefix):
                    job = runner.get_job(
                        parsed.path.removeprefix(prefix).strip("/"),
                        self.headers.get("X-Argos-Delivery-Owner", ""),
                    )
                    if job is None:
                        self._send_json({"error": "job not found or delivery locked"}, HTTPStatus.CONFLICT)
                        return
                    self._send_json(_job_payload(job), HTTPStatus.OK)
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
                """ジョブ作成や配信済み更新を受け付ける。"""
                if not _is_authorized(self.headers.get("Authorization", ""), token):
                    self._send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                parsed = urlparse(self.path)
                if parsed.path == "/api/jobs/claim":
                    owner = self.headers.get("X-Argos-Delivery-Owner", "")
                    if not owner:
                        self._send_json({"error": "delivery owner is required"}, HTTPStatus.BAD_REQUEST)
                        return
                    jobs = runner.claim_undelivered(owner)
                    self._send_json({"jobs": [_job_payload(job) for job in jobs]}, HTTPStatus.OK)
                    return
                if parsed.path == "/api/jobs":
                    try:
                        payload = self._read_json(MAX_BODY_BYTES, allow_empty=True)
                        job = runner.start_job(
                            str(payload.get("slot_name", "")),
                            str(payload.get("provider", "")),
                            str(payload.get("prompt", "")),
                            str(payload.get("response_target", "local")),
                            self.headers.get("X-Argos-Delivery-Owner", ""),
                        )
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    except AgentSlotBusyError as exc:
                        self._send_json(
                            {
                                "error": str(exc),
                                "active_job_id": exc.job.job_id,
                            },
                            HTTPStatus.CONFLICT,
                        )
                        return
                    self._send_json(_job_payload(job), HTTPStatus.ACCEPTED)
                    return
                suffix = "/deliver"
                if parsed.path.startswith("/api/jobs/") and parsed.path.endswith(suffix):
                    job_id = parsed.path.removeprefix("/api/jobs/")[: -len(suffix)].strip("/")
                    delivered = runner.mark_delivered(
                        job_id,
                        self.headers.get("X-Argos-Delivery-Owner", ""),
                    )
                    if delivered is None:
                        self._send_json({"error": "job not found or delivery locked"}, HTTPStatus.CONFLICT)
                        return
                    self._send_json(_job_payload(delivered), HTTPStatus.OK)
                    return
                if parsed.path == "/api/slots/reset":
                    try:
                        payload = self._read_json(MAX_BODY_BYTES, allow_empty=True)
                        runner.reset_slot(str(payload.get("slot_name", "")), str(payload.get("provider", "")))
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json({"ok": True}, HTTPStatus.OK)
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

            def log_message(self, format: str, *args: object) -> None:
                """標準エラーではなくloggingへHTTPアクセスログを出す。"""
                log.info("agent-runner http: " + format, *args)

        return Handler


def _settings_for_slot(settings: Settings, slot: AgentSlot) -> Settings:
    """指定スロットだけを持つ設定へ変換する。"""
    from dataclasses import replace

    return replace(settings, agent_provider=slot.provider, agent_slots=(slot,), agent_runner_url="")


def _slot_key(slot: AgentSlot) -> str:
    """スロット識別キーを返す。"""
    return _slot_key_values(slot.name, slot.provider)


def _slot_key_values(name: str, provider: str) -> str:
    """スロット名とproviderから識別キーを返す。"""
    return f"{provider.strip().lower()}\0{name.strip()}"


def _is_authorized(header: str, token: str) -> bool:
    """Bearer認証が有効ならヘッダーを検証する。トークン未設定なら無認証で通す。"""
    if not token:
        return True
    return bearer_header_matches(header, token)


def _job_payload(job: AgentJob) -> dict[str, object]:
    """HTTPレスポンス用にジョブ状態と結果を辞書へ変換する。"""
    payload = asdict(job)
    if Path(job.output_path).exists():
        # 実行中も逐次flushされる出力。ポーリング側がここから差分を取り出す。
        payload["output"] = Path(job.output_path).read_text(encoding="utf-8")
    if Path(job.result_path).exists():
        payload["result"] = Path(job.result_path).read_text(encoding="utf-8")
    if Path(job.error_path).exists():
        payload["error"] = Path(job.error_path).read_text(encoding="utf-8")
    return payload
