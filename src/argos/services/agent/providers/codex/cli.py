"""Codex CLI クライアント。"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path

from typing_extensions import override

from argos.config.agent_slot import AgentSlot
from argos.config.settings import (
    Settings,
    resolve_agent_slot_command,
    resolve_agent_slot_extra_args,
    resolve_agent_slot_model,
)
from argos.services.agent.providers.codex.citations import (
    format_citation_sources,
    load_citation_sources,
)
from argos.services.agent.providers.codex.events import (
    extract_session_id,
    extract_text_delta,
    load_event,
)
from argos.services.agent.response_text import CitationStreamFilter, strip_citations
from argos.services.agent.session_store import SlotSessionStore, slot_key
from argos.services.agent.slot_conversations import SlotConversationClient
from argos.services.agent.voice_hint import CODEX_VOICE_CONFIG
from argos.value_types.json_types import JsonObject

log = logging.getLogger(__name__)


@dataclass
class CodexConversation:
    """Codex CLI の会話スロット状態。"""

    slot: AgentSlot
    started: bool = False
    session_id: str = ""


@dataclass
class CodexOutputState:
    """一回のCodex実行で受け取った本文と引用状態を保持する。"""

    stream_mode: bool
    emitted: str = ""
    citation_filter: CitationStreamFilter = field(default_factory=CitationStreamFilter)
    citation_ids: tuple[str, ...] = ()


class CodexSessionStore(SlotSessionStore):
    """Codex セッションIDをArgos管理ファイルに保存する。"""

    def __init__(self, path: Path, fallback_paths: tuple[Path, ...] = ()) -> None:
        """保存先ファイルを初期化する。"""
        super().__init__(path, label="Codex セッションID", fallback_paths=fallback_paths)


def _session_store_path(settings: Settings) -> Path:
    """Argosのセッション保存ファイルを返す。"""
    return Path(settings.agent.state_path).expanduser()


def _legacy_session_store_paths(settings: Settings) -> tuple[Path, ...]:
    """旧CODEX_HOME配下のセッション保存候補を返す。"""
    homes = [
        settings.codex.home,
        os.environ.get("CODEX_HOME", ""),
        str(Path.home() / ".codex"),
    ]
    paths = []
    for home in homes:
        if home:
            path = Path(home).expanduser() / "argos-sessions.json"
            if path not in paths:
                paths.append(path)
    return tuple(paths)


def _legacyslot_key(slot: AgentSlot, settings: Settings) -> str:
    """旧Codexスロット形式の保存キーを作る。"""
    raw = "\0".join((slot.name, slot.cwd, settings.codex.home, settings.codex.model))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class CodexCliClient(SlotConversationClient[CodexConversation]):
    """codex exec / codex exec resume を使って Codex と対話する。"""

    def __init__(self, settings: Settings) -> None:
        """設定から会話スロットを初期化する。"""
        super().__init__(settings, [])
        self._store = CodexSessionStore(_session_store_path(settings), _legacy_session_store_paths(settings))
        for slot in settings.agent.slots:
            if slot.provider.lower() != "codex":
                raise ValueError(f"Codexクライアントでは扱えないスロットです: {slot.name} provider={slot.provider}")
            store_path = _session_store_path(settings)
            stored_key = slot_key(slot)
            session_id = self._store.load(stored_key) or self._store.load(_legacyslot_key(slot, settings))
            log.info(
                "Codex セッション保存設定: slot=%s path=%s key=%s loaded=%s",
                slot.name,
                store_path,
                stored_key[:12],
                bool(session_id),
            )
            self._conversations.append(CodexConversation(slot=slot, session_id=session_id))

    @override
    def ask_stream(self, prompt: str) -> Generator[str, None, None]:
        """現在の会話スロットへプロンプトを送り、応答差分を順に返す。"""
        conversation = self._conversations[self._index]
        with tempfile.NamedTemporaryFile(prefix="argos-codex-", suffix=".txt", delete=False) as output_path:
            pass
        started_at = time.time()
        # "stream"(既定)は途中経過を逐次読み上げる。"final"は途中経過を読み上げず、
        # 完了後のまとめだけを1回読み上げる。Codexの完了後の出力は途中経過の続きではなく
        # 全体を再構成したまとめのことがあり、両方読み上げると同じ内容を2回話してしまうため。
        output_state = CodexOutputState(stream_mode=self._settings.codex.stream_mode != "final")
        try:
            process, store_path = self._start_process(conversation, output_path.name, prompt)
            yield from self._read_process_events(process, conversation, store_path, output_state)
            self._wait_for_process(process)
            self._ensure_session_id(conversation, started_at, store_path)
            conversation.started = True
            text = Path(output_path.name).read_text(encoding="utf-8").strip()
            yield from self._finish_response(output_state, text)
            source_text = self._citation_source_text(conversation.session_id, output_state.citation_ids)
            if source_text:
                yield source_text
        finally:
            with contextlib.suppress(OSError):
                os.remove(output_path.name)

    def _start_process(
        self,
        conversation: CodexConversation,
        output_path: str,
        prompt: str,
    ) -> tuple[subprocess.Popen[str], Path]:
        """Codex CLIプロセスを開始し、標準入力へ依頼本文を渡す。"""
        command = self._build_command(conversation, output_path)
        environment = self._build_env()
        store_path = _session_store_path(self._settings)
        log.info(
            "Codex CLI 実行: slot=%s cwd=%s codex_home=%s store=%s command=%s",
            conversation.slot.name,
            conversation.slot.cwd,
            environment.get("CODEX_HOME", ""),
            store_path,
            command,
        )
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=conversation.slot.cwd,
            env=environment,
        )
        assert process.stdin is not None
        process.stdin.write(prompt)
        process.stdin.close()
        return process, store_path

    def _read_process_events(
        self,
        process: subprocess.Popen[str],
        conversation: CodexConversation,
        store_path: Path,
        output_state: CodexOutputState,
    ) -> Generator[str, None, None]:
        """Codex JSONLからセッションIDと未出力の表示本文を取り出す。"""
        assert process.stdout is not None
        for line in process.stdout:
            event = load_event(line)
            self._save_event_session_id(event, conversation, store_path)
            delta = extract_text_delta(event, output_state.emitted)
            if not delta:
                continue
            output_state.emitted += delta
            if output_state.stream_mode:
                visible_delta = output_state.citation_filter.push(delta)
                if visible_delta:
                    yield visible_delta

    def _save_event_session_id(
        self,
        event: JsonObject,
        conversation: CodexConversation,
        store_path: Path,
    ) -> None:
        """イベントで新しいセッションIDを受け取った場合だけ永続化する。"""
        session_id = extract_session_id(event)
        if not session_id or session_id == conversation.session_id:
            return
        conversation.session_id = session_id
        log.info(
            "Codex セッションIDを保存: slot=%s session_id=%s store=%s",
            conversation.slot.name,
            session_id,
            store_path,
        )
        self._store.save(slot_key(conversation.slot), session_id)

    @staticmethod
    def _wait_for_process(process: subprocess.Popen[str]) -> None:
        """Codex CLIの終了を確認し、失敗時は標準エラーを含めて通知する。"""
        stderr = process.stderr.read() if process.stderr else ""
        return_code = process.wait(timeout=10)
        if return_code != 0:
            raise RuntimeError(f"codex-cli エラー {return_code}: {stderr[-1000:]}")

    def _ensure_session_id(
        self,
        conversation: CodexConversation,
        started_at: float,
        store_path: Path,
    ) -> None:
        """標準出力にIDがない場合だけ最新セッションファイルから補完する。"""
        if conversation.session_id:
            return
        session_id = _load_recent_session_id(conversation.slot, self._settings, started_at)
        if not session_id:
            return
        conversation.session_id = session_id
        log.info(
            "Codex セッションIDを保存: slot=%s session_id=%s store=%s source=session-file",
            conversation.slot.name,
            session_id,
            store_path,
        )
        self._store.save(slot_key(conversation.slot), session_id)

    @staticmethod
    def _finish_response(output_state: CodexOutputState, text: str) -> Generator[str, None, None]:
        """出力方式に応じて最終本文を補完し、引用参照IDを確定する。"""
        if not output_state.stream_mode or not output_state.emitted:
            visible_text, output_state.citation_ids = strip_citations(text)
            if visible_text:
                yield visible_text
            return
        output_state.citation_ids = output_state.citation_filter.citation_ids
        pending_text = output_state.citation_filter.finish()
        if pending_text:
            yield pending_text

    def reset_current(self) -> None:
        """現在のスロットを新規会話として扱う。"""
        conversation = self._conversations[self._index]
        conversation.started = False
        conversation.session_id = ""
        self._store.clear(slot_key(conversation.slot))

    def _build_command(self, conversation: CodexConversation, output_path: str) -> list[str]:
        """Codex CLI のコマンドラインを構築する。"""
        slot = conversation.slot
        if conversation.session_id:
            base = self._exec_base(slot)
            base.extend(["resume", "--all", "--skip-git-repo-check"])
            prompt_args = [conversation.session_id, "-"]
        elif conversation.started:
            base = self._exec_base(slot)
            base.extend(["resume", "--last", "--all", "--skip-git-repo-check"])
            prompt_args = ["-"]
        else:
            base = self._exec_base(slot)
            base.extend(["--skip-git-repo-check", "-C", slot.cwd])
            if not self._settings.codex.bypass_sandbox:
                base.extend(["-s", self._settings.codex.sandbox])
            prompt_args = ["-"]
        model = resolve_agent_slot_model(self._settings, slot)
        if model:
            base.extend(["-m", model])
        extra_args = list(resolve_agent_slot_extra_args(self._settings, slot))
        if "--json" not in extra_args:
            extra_args.append("--json")
        base.extend(extra_args)
        base.extend(["-o", output_path])
        base.extend(prompt_args)
        return base

    def _exec_base(self, slot: AgentSlot) -> list[str]:
        """Codex exec の共通起動オプションを返す。"""
        # 音声で話す指示。Codex は会話を始めたときの指示を続きの会話でも使う。
        base = [resolve_agent_slot_command(self._settings, slot), "exec", "-c", CODEX_VOICE_CONFIG]
        if self._settings.codex.bypass_sandbox:
            base.append("--dangerously-bypass-approvals-and-sandbox")
        return base

    def _build_env(self) -> dict[str, str]:
        """Codex 用の環境変数を作成する。"""
        env = os.environ.copy()
        if self._settings.codex.home:
            env["CODEX_HOME"] = self._settings.codex.home
        return env

    def _citation_source_text(self, session_id: str, citation_ids: tuple[str, ...]) -> str:
        """Codexセッションの参照IDを画面表示用の出典一覧へ変換する。"""
        codex_home = Path(
            self._settings.codex.home
            or os.environ.get("CODEX_HOME", "")
            or Path.home() / ".codex"
        ).expanduser()
        sources = load_citation_sources(codex_home, session_id, citation_ids)
        return format_citation_sources(sources)


def _load_recent_session_id(slot: AgentSlot, settings: Settings, started_at: float) -> str:
    """直近に更新された Codex セッションファイルからIDを取り出す。"""
    codex_home = settings.codex.home or os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    sessions_dir = Path(codex_home).expanduser() / "sessions"
    if not sessions_dir.exists():
        return ""
    try:
        files = sorted(sessions_dir.rglob("*.jsonl"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        log.exception("Codex セッションファイル一覧の取得に失敗しました: %s", sessions_dir)
        return ""
    for path in files[:20]:
        try:
            if path.stat().st_mtime < started_at - 1:
                continue
            first_line = path.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError):
            continue
        event = load_event(first_line)
        if event.get("type") != "session_meta":
            continue
        payload = event.get("payload", {})
        if not isinstance(payload, dict):
            continue
        if payload.get("cwd") != slot.cwd:
            continue
        session_id = extract_session_id(event)
        if session_id:
            log.info("Codex セッションファイル検出: slot=%s file=%s", slot.name, path)
            return session_id
    return ""


