"""Claude Code (claude) CLI クライアント。

このモジュールは、ARGOSからClaude Codeを非対話モード（プリントモード）で
安全かつセッションを維持して呼び出すためのクライアントを提供します。
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import uuid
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
from argos.services.agent.voice_hint import VOICE_SYSTEM_INSTRUCTION

log = logging.getLogger(__name__)


MAX_ERROR_CHARS = 1000


class _StreamOutput:
    """stream-json の1行ずつから、届いた差分と最後の result 本文を集める。"""

    def __init__(self) -> None:
        """まだ何も届いていない状態で始める。"""
        self.streamed_text = ""
        self.result_text = ""

    def read_line(self, line: str) -> str:
        """1行を読み、新しく届いた本文の差分を返す。差分でなければ空文字を返す。"""
        try:
            event = json.loads(line.strip())
        except json.JSONDecodeError:
            return ""
        if not isinstance(event, dict):
            return ""
        if event.get("type") == "result":
            self.result_text = str(event.get("result", "") or "")
            log.info("Claudeジョブが正常に完了しました。Cost: %s, Usage: %s", event.get("total_cost_usd"), event.get("usage"))
            return ""
        text = _text_delta(event)
        self.streamed_text += text
        return text


def _text_delta(event: dict[str, object]) -> str:
    """--include-partial-messages で届く stream_event/content_block_delta の text_delta を取り出す。"""
    inner = event.get("event") if event.get("type") == "stream_event" else None
    if not isinstance(inner, dict) or inner.get("type") != "content_block_delta":
        return ""
    delta = inner.get("delta")
    if not isinstance(delta, dict) or delta.get("type") != "text_delta":
        return ""
    text = delta.get("text", "")
    return text if isinstance(text, str) else ""


@dataclass
class ClaudeConversation:
    """Claude CLI の会話スロット状態。"""

    slot: AgentSlot
    session_id: str = ""


class ClaudeSessionStore(SlotSessionStore):
    """Claude セッションIDをArgosの管理ファイルに保存・管理するクラス。"""

    def __init__(self, path: Path) -> None:
        """保存先ファイルを初期化する。

        Args:
            path: セッションIDを保存するJSONファイルのパス
        """
        super().__init__(path, label="Claude セッションID")


def _session_store_path(settings: Settings) -> Path:
    """Argosのセッション保存ファイルを返す。

    Args:
        settings: ARGOS設定
    Returns:
        保存先ファイルのPathオブジェクト
    """
    return Path(settings.agent.state_path).expanduser()


class ClaudeCliClient(SlotConversationClient[ClaudeConversation]):
    """claude コマンドの非対話実行（-p）を用いて対話を行うクライアントクラス。"""

    def __init__(self, settings: Settings) -> None:
        """設定から会話スロットとセッションストアを初期化する。

        Args:
            settings: ARGOS設定
        """
        super().__init__(settings, [])
        self._store = ClaudeSessionStore(_session_store_path(settings))
        for slot in settings.agent.slots:
            if slot.provider.lower() not in {"claude", "claudecode"}:
                raise ValueError(f"Claudeクライアントでは扱えないスロットです: {slot.name} provider={slot.provider}")
            stored_key = slot_key(slot)
            session_id = self._store.load(stored_key)
            log.info(
                "Claude セッション保存設定: slot=%s path=%s key=%s loaded=%s",
                slot.name,
                _session_store_path(settings),
                stored_key[:12],
                bool(session_id),
            )
            self._conversations.append(ClaudeConversation(slot=slot, session_id=session_id))

    @override
    def ask_stream(self, prompt: str) -> Generator[str, None, None]:
        """現在の会話スロットへプロンプトを送り、応答の差分を順次生成して返す。

        Args:
            prompt: 送信するプロンプト
        Yields:
            応答テキストの差分（チャンク）
        """
        conversation = self._conversations[self._index]
        is_new_session = self._ensure_session_id(conversation)
        command = self._build_command(conversation, prompt, is_new_session=is_new_session)
        log.info(
            "Claude CLI 実行: slot=%s cwd=%s session_id=%s command=%s",
            conversation.slot.name,
            conversation.slot.cwd,
            conversation.session_id,
            command,
        )
        # stdin=subprocess.DEVNULL を指定して完全に非対話（non-interactive）として認識させる
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=conversation.slot.cwd,
        )
        assert proc.stdout is not None
        # 差分が来ない場合は result の本文を完了時に返す
        output = _StreamOutput()
        for line in proc.stdout:
            text = output.read_line(line)
            if text:
                yield text
        stderr = proc.stderr.read() if proc.stderr else ""
        return_code = proc.wait()
        if return_code != 0:
            # エラー発生時はセッションをクリアして例外を投げる
            log.error("claude-cli 実行エラー %s: %s", return_code, stderr)
            self.reset_current()
            raise RuntimeError(f"claude-cli エラー {return_code}: {stderr[-MAX_ERROR_CHARS:]}")
        if not output.streamed_text and output.result_text:
            yield output.result_text

    def _ensure_session_id(self, conversation: ClaudeConversation) -> bool:
        """会話にセッションIDがなければ新しく作って保存する。新しく作ったら True を返す。"""
        if conversation.session_id:
            return False
        conversation.session_id = str(uuid.uuid4())
        log.info("新規のセッションIDを生成しました: %s", conversation.session_id)
        self._store.save(slot_key(conversation.slot), conversation.session_id)
        return True

    def _build_command(self, conversation: ClaudeConversation, prompt: str, *, is_new_session: bool) -> list[str]:
        """スロットの設定（コマンド・モデル・追加の引数）とセッションから、claude の起動コマンドを組み立てる。"""
        configured_command = resolve_agent_slot_command(self._settings, conversation.slot)
        default_user_command = str(Path.home() / ".local/bin/claude")
        fallback = default_user_command if configured_command == "claude" else configured_command
        command = [
            shutil.which(configured_command) or fallback,
            "-p",
            "--output-format", "stream-json",
            "--verbose",
            # assistantのテキストをトークン単位の差分(stream_event/content_block_delta)で受け取るために必須
            "--include-partial-messages",
            # 確認ダイアログを出さずに自動で進めるためのオプション
            "--permission-mode", "bypassPermissions",
            # 音声で話す指示。システム指示なので会話の履歴に残らず、要約されても消えない。
            "--append-system-prompt", VOICE_SYSTEM_INSTRUCTION,
        ]
        model = resolve_agent_slot_model(self._settings, conversation.slot)
        if model:
            command.extend(["--model", model])
        command.extend(resolve_agent_slot_extra_args(self._settings, conversation.slot))
        command.extend(["--session-id" if is_new_session else "--resume", conversation.session_id])
        # 発話がハイフンで始まってもClaude CLIのオプションとして解釈させない。
        command.extend(["--", prompt])
        return command

    def reset_current(self) -> None:
        """現在のスロットを新規会話として初期化する。"""
        conversation = self._conversations[self._index]
        conversation.session_id = ""
        self._store.clear(slot_key(conversation.slot))
        log.info("スロット %s のセッションをリセットしました。", conversation.slot.name)
