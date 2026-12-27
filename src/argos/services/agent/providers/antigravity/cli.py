"""Antigravity CLI クライアント。"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from typing_extensions import override

from argos.config.agent_slot import AgentSlot
from argos.config.settings import (
    Settings,
    resolve_agent_slot_command,
    resolve_agent_slot_extra_args,
    resolve_agent_slot_model,
)
from argos.services.agent.session_store import SlotSessionStore, slot_key
from argos.services.agent.slot_conversations import SlotConversationClient
from argos.services.agent.voice_hint import (
    ensure_antigravity_voice_agent,
    without_option,
)
from argos.value_types.json_types import JsonObject

log = logging.getLogger(__name__)

ANTIGRAVITY_RAW_LOG_PATH = Path("/tmp/argos/antigravity-raw.log")
ANTIGRAVITY_ERROR_LOG_PATH = Path("/tmp/argos/antigravity-error.log")


@dataclass
class AntigravityConversation:
    """Antigravity CLI の会話スロット状態。"""

    slot: AgentSlot
    conversation_id: str = ""


@dataclass(frozen=True)
class AntigravityTranscriptSnapshot:
    """agy 実行前の transcript 状態。"""

    conversation_id: str
    path: Path | None
    line_count: int


class AntigravitySessionStore(SlotSessionStore):
    """Antigravity の会話IDをArgos管理ファイルに保存する。"""

    def __init__(self, path: Path) -> None:
        """保存先ファイルを初期化する。"""
        super().__init__(path, label="Antigravity 会話ID")


class AntigravityCliClient(SlotConversationClient[AntigravityConversation]):
    """agy CLI を使って Antigravity と対話する。"""

    def __init__(self, settings: Settings) -> None:
        """設定から会話スロットを初期化する。"""
        super().__init__(settings, [])
        self._store = AntigravitySessionStore(Path(settings.agent.state_path).expanduser())
        for slot in settings.agent.slots:
            if slot.provider.lower() != "antigravity":
                raise ValueError(f"Antigravityクライアントでは扱えないスロットです: {slot.name} provider={slot.provider}")
            conversation_id = (
                self._store.load(slot_key(slot))
                if settings.antigravity.continue_session and settings.antigravity.resume_saved
                else ""
            )
            log.info(
                "Antigravity セッション保存設定: slot=%s path=%s key=%s loaded=%s",
                slot.name,
                Path(settings.agent.state_path).expanduser(),
                slot_key(slot)[:12],
                bool(conversation_id),
            )
            self._conversations.append(
                AntigravityConversation(
                    slot=slot, conversation_id=conversation_id
                )
            )

    @override
    def ask_stream(self, prompt: str) -> Generator[str, None, None]:
        """現在の会話スロットへプロンプトを送り、応答差分を順に返す。"""
        conversation = self._conversations[self._index]
        snapshot = _snapshot_transcript(self._settings, conversation)
        command = self._build_command(conversation, prompt)
        log.info("Antigravity CLI 実行: slot=%s cwd=%s command=%s", conversation.slot.name, conversation.slot.cwd, command)
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=conversation.slot.cwd,
            env=os.environ.copy(),
            bufsize=0,
        )
        stdout, stderr = proc.communicate()
        _write_debug_log(ANTIGRAVITY_RAW_LOG_PATH, stdout)
        _write_debug_log(ANTIGRAVITY_ERROR_LOG_PATH, stderr)
        if proc.returncode != 0:
            raise RuntimeError(f"antigravity-cli エラー {proc.returncode}: {stderr[-1000:]}")

        json_conversation_id, json_answer = _parse_json_output(stdout)
        conversation_id = json_conversation_id or _load_last_conversation_id(self._settings, conversation.slot)
        if self._settings.antigravity.continue_session and conversation_id and conversation_id != conversation.conversation_id:
            conversation.conversation_id = conversation_id
            self._store.save(slot_key(conversation.slot), conversation_id)

        if json_answer:
            yield json_answer
            return

        transcript_path = _resolve_transcript_after_run(self._settings, conversation, snapshot, conversation_id)
        if transcript_path is None:
            raise RuntimeError("Antigravity transcript が見つかりません")
        start_line = snapshot.line_count if transcript_path == snapshot.path else 0
        answer = _extract_latest_done_planner_response(transcript_path, start_line)
        if not answer:
            raise RuntimeError("Antigravity transcript から今回の回答を取得できませんでした")
        yield answer

    def reset_current(self) -> None:
        """現在のスロットを新規会話として扱う。"""
        conversation = self._conversations[self._index]
        conversation.conversation_id = ""
        self._store.clear(slot_key(conversation.slot))

    def _build_command(self, conversation: AntigravityConversation, prompt: str) -> list[str]:
        """Antigravity CLI のコマンドラインを構築する。"""
        command = [resolve_agent_slot_command(self._settings, conversation.slot)]
        if self._settings.antigravity.skip_permissions:
            command.append("--dangerously-skip-permissions")
        if self._settings.antigravity.sandbox:
            command.append("--sandbox")
        if self._settings.antigravity.print_timeout:
            command.extend(["--print-timeout", self._settings.antigravity.print_timeout])
        model = resolve_agent_slot_model(self._settings, conversation.slot)
        if model:
            command.extend(["--model", model])
        if self._settings.antigravity.continue_session and conversation.conversation_id:
            command.extend(["--conversation", conversation.conversation_id])
        extra_args = resolve_agent_slot_extra_args(self._settings, conversation.slot)
        if without_option(extra_args, "--agent"):
            command.extend(["--agent", ensure_antigravity_voice_agent()])
        if not any(arg == "--output-format" or arg.startswith("--output-format=") for arg in extra_args):
            command.extend(["--output-format", "json"])
        command.extend(extra_args)
        command.extend(["--print", f"{self._settings.antigravity.prompt_prefix}{prompt}"])
        return command


def _parse_json_output(stdout: str) -> tuple[str, str]:
    """agy --output-format json の標準出力から会話IDと最終応答本文を取り出す。"""
    text = stdout.strip()
    if not text:
        return "", ""
    candidates = [text]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        candidates.append(lines[-1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        raw_id = data.get("conversation_id") or data.get("conversationId") or ""
        conversation_id = raw_id.strip() if isinstance(raw_id, str) else ""
        raw_response = data.get("response")
        response = raw_response.removesuffix("\n").strip() if isinstance(raw_response, str) else ""
        return conversation_id, response
    return "", ""


def _load_last_conversation_id(settings: Settings, slot: AgentSlot) -> str:
    """Antigravity の最新会話キャッシュからスロットの会話IDを取得する。"""
    cache_path = Path(settings.antigravity.home).expanduser() / "cache" / "last_conversations.json"
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    value = data.get(slot.cwd, "")
    return value if isinstance(value, str) else ""


def _snapshot_transcript(settings: Settings, conversation: AntigravityConversation) -> AntigravityTranscriptSnapshot:
    """agy実行前の会話IDとtranscript行数を記録する。"""
    conversation_id = conversation.conversation_id
    path = _find_transcript_path(settings, conversation_id) if conversation_id else None
    return AntigravityTranscriptSnapshot(
        conversation_id=conversation_id,
        path=path,
        line_count=_count_lines(path) if path else 0,
    )


def _resolve_transcript_after_run(
    settings: Settings,
    conversation: AntigravityConversation,
    snapshot: AntigravityTranscriptSnapshot,
    latest_conversation_id: str,
) -> Path | None:
    """agy実行後に読むべきtranscriptパスを返す。"""
    conversation_id = conversation.conversation_id or latest_conversation_id or snapshot.conversation_id
    return _find_transcript_path(settings, conversation_id)


def _find_transcript_path(settings: Settings, conversation_id: str) -> Path | None:
    """会話IDに対応するtranscriptファイルを返す。"""
    if not conversation_id:
        return None
    log_dir = Path(settings.antigravity.home).expanduser() / "brain" / conversation_id / ".system_generated" / "logs"
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        path = log_dir / name
        if path.exists():
            return path
    return None


def _count_lines(path: Path | None) -> int:
    """ファイルの行数を返す。"""
    if path is None:
        return 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as file:
            return sum(1 for _ in file)
    except (OSError, UnicodeError):
        return 0


def _extract_latest_done_planner_response(path: Path, start_line: int) -> str:
    """追加行の末尾から最新の完了済みPLANNER_RESPONSE本文を取り出す。"""
    entries = _read_jsonl_entries(path)
    for entry in reversed(entries[start_line:]):
        if _is_done_planner_response(entry):
            content = entry.get("content", "")
            return content if isinstance(content, str) else ""
    return ""


def _read_jsonl_entries(path: Path) -> list[JsonObject]:
    """JSONLファイルを辞書のリストとして読み込む。"""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as file:
            return [entry for entry in map(_parse_json_object, file) if entry is not None]
    except (OSError, UnicodeError):
        return []


def _parse_json_object(line: str) -> JsonObject | None:
    """1行を JSON のオブジェクトとして読む。空行・壊れた行・オブジェクト以外は None を返す。"""
    if not line.strip():
        return None
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _is_done_planner_response(entry: JsonObject) -> bool:
    """回答本文として扱える完了済みPLANNER_RESPONSEか判定する。"""
    return (
        entry.get("source") == "MODEL"
        and entry.get("type") == "PLANNER_RESPONSE"
        and entry.get("status") == "DONE"
        and isinstance(entry.get("content"), str)
        and bool(entry.get("content"))
    )


def _write_debug_log(path: Path, text: str) -> None:
    """デバッグ用にagyの出力を保存する。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        log.exception("Antigravity デバッグログの保存に失敗しました: %s", path)
