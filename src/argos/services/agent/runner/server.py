"""Runner を HTTP の API として公開する（Bearer 認証・ジョブの作成・状態・配信）。"""

from __future__ import annotations

import logging
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from argos.services.agent.runner.agent_runner import AgentRunner, AgentSlotBusyError
from argos.services.agent.runner.job_store import AgentJob
from argos.services.http_base import JsonRequestHandler, bearer_header_matches
from argos.value_types.json_types import JsonObject

log = logging.getLogger(__name__)


MAX_BODY_BYTES = 1024 * 1024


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
        routes = _RunnerRoutes(self._runner)
        token = self._token

        class Handler(JsonRequestHandler):
            """Agent Runner HTTPハンドラー。"""

            def do_GET(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
                """ジョブ状態や未配信ジョブを返す。"""
                self._reply(lambda path, owner: routes.get(path, owner))

            def do_POST(self) -> None:  # noqa: N802 - http.server が do_<HTTPメソッド名> の名前で呼ぶため
                """ジョブ作成や配信済み更新を受け付ける。"""
                self._reply(lambda path, owner: routes.post(path, owner, lambda: self._read_json(MAX_BODY_BYTES, allow_empty=True)))

            def _reply(self, route: Callable[[str, str], _Reply]) -> None:
                """認証を確かめてから、パスと配信の持ち主で処理を選び、結果を JSON で返す。"""
                if not _is_authorized(self.headers.get("Authorization", ""), token):
                    self._send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                payload, status = route(urlparse(self.path).path, self.headers.get("X-Argos-Delivery-Owner", ""))
                self._send_json(payload, status)

            def log_message(self, format: str, *args: object) -> None:
                """標準エラーではなくloggingへHTTPアクセスログを出す。"""
                log.info("agent-runner http: " + format, *args)

        return Handler


_Reply = tuple[dict[str, object], HTTPStatus]


JOBS_PREFIX = "/api/jobs/"


DELIVER_SUFFIX = "/deliver"


NOT_FOUND_REPLY: _Reply = ({"error": "not found"}, HTTPStatus.NOT_FOUND)


LOCKED_REPLY: _Reply = ({"error": "job not found or delivery locked"}, HTTPStatus.CONFLICT)


class _RunnerRoutes:
    """Runner の HTTP API の各パスを、Runner の操作と応答の JSON に結び付ける。"""

    def __init__(self, runner: AgentRunner) -> None:
        """操作する Runner を受け取る。"""
        self._runner = runner

    def get(self, path: str, owner: str) -> _Reply:
        """未配信ジョブの一覧か、1件のジョブの状態を返す。"""
        if path == "/api/jobs":
            return {"jobs": [_job_payload(job) for job in self._runner.list_undelivered()]}, HTTPStatus.OK
        if not path.startswith(JOBS_PREFIX):
            return NOT_FOUND_REPLY
        job = self._runner.get_job(path.removeprefix(JOBS_PREFIX).strip("/"), owner)
        return (_job_payload(job), HTTPStatus.OK) if job is not None else LOCKED_REPLY

    def post(self, path: str, owner: str, read_body: Callable[[], JsonObject]) -> _Reply:
        """ジョブの受け取り・作成・配信済みの印・スロットのリセットを行う。"""
        exact_routes: dict[str, Callable[[], _Reply]] = {
            "/api/jobs/claim": lambda: self._claim(owner),
            "/api/jobs": lambda: self._start_job(owner, read_body),
            "/api/slots/reset": lambda: self._reset_slot(read_body),
        }
        if path in exact_routes:
            return exact_routes[path]()
        if path.startswith(JOBS_PREFIX) and path.endswith(DELIVER_SUFFIX):
            return self._deliver(path.removeprefix(JOBS_PREFIX)[: -len(DELIVER_SUFFIX)].strip("/"), owner)
        return NOT_FOUND_REPLY

    def _claim(self, owner: str) -> _Reply:
        """配信の持ち主として、未配信ジョブをまとめて受け取る。"""
        if not owner:
            return {"error": "delivery owner is required"}, HTTPStatus.BAD_REQUEST
        return {"jobs": [_job_payload(job) for job in self._runner.claim_undelivered(owner)]}, HTTPStatus.OK

    def _start_job(self, owner: str, read_body: Callable[[], JsonObject]) -> _Reply:
        """リクエストの中身からジョブを作る。スロットが使用中なら、動いているジョブを返す。"""
        try:
            payload = read_body()
            job = self._runner.start_job(
                str(payload.get("slot_name", "")),
                str(payload.get("provider", "")),
                str(payload.get("prompt", "")),
                str(payload.get("response_target", "local")),
                owner,
            )
        except ValueError as exc:
            return {"error": str(exc)}, HTTPStatus.BAD_REQUEST
        except AgentSlotBusyError as exc:
            return {"error": str(exc), "active_job_id": exc.job.job_id}, HTTPStatus.CONFLICT
        return _job_payload(job), HTTPStatus.ACCEPTED

    def _deliver(self, job_id: str, owner: str) -> _Reply:
        """ジョブに配信済みの印を付ける。"""
        delivered = self._runner.mark_delivered(job_id, owner)
        return (_job_payload(delivered), HTTPStatus.OK) if delivered is not None else LOCKED_REPLY

    def _reset_slot(self, read_body: Callable[[], JsonObject]) -> _Reply:
        """スロットの会話を新しく始め直す。"""
        try:
            payload = read_body()
            self._runner.reset_slot(str(payload.get("slot_name", "")), str(payload.get("provider", "")))
        except ValueError as exc:
            return {"error": str(exc)}, HTTPStatus.BAD_REQUEST
        return {"ok": True}, HTTPStatus.OK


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
