"""今のスロットの会話履歴を要約し、新しいセッションへ引き継ぐ。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from argos.services.agent.client import AgentClient
from argos.services.dashboard.dashboard_models import Message
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

COMPACTION_INSTRUCTION = (
    "次の会話履歴を、新しいセッションへ引き継ぐために簡潔に要約してください。"
    "確定事項、未完了の作業、重要な固有名詞やパスを優先し、推測は加えないでください。"
    "要約本文だけを返してください。\n\n"
)


@runtime_checkable
class ResumeMemoryStore(Protocol):
    """次のセッションへ渡す要約を保存できるエージェント。"""

    def save_resume_memory(self, summary: str) -> None:
        """今のスロットの次のセッションへ渡す要約を保存する。"""


def compaction_prompt(messages: list[Message]) -> str:
    """会話履歴を、要約を頼む依頼文にする。"""
    history = "\n".join(
        f"{'ユーザー' if item['role'] == 'user' else 'アシスタント'}: {item['text']}" for item in messages
    )
    return COMPACTION_INSTRUCTION + history


class SessionCompaction:
    """会話履歴の要約と新しいセッションの準備を、バックグラウンドで進める。"""

    def __init__(
        self, agent: AgentClient, dashboard: DashboardState, report_error: Callable[[str, Exception], None]
    ) -> None:
        """エージェント・表示状態と、エラーの知らせ先を受け取る。"""
        self._agent = agent
        self._dashboard = dashboard
        self._report_error = report_error

    def start(self) -> None:
        """今のスロットの引き継ぎを始める。引き継ぐ会話がなければ ValueError。"""
        name, provider = self._agent.current_name, self._agent.current_provider
        messages = self._dashboard.slot_messages(name, provider)
        if not messages:
            raise ValueError("引き継ぐ会話履歴がありません")
        threading.Thread(
            target=self._compact, args=((name, provider), messages), name="conversation-compaction", daemon=True
        ).start()

    def _compact(self, slot: tuple[str, str], messages: list[Message]) -> None:
        """会話履歴を要約し、次回だけ注入する状態でセッションをリセットする。"""
        name, provider = slot
        self._dashboard.set_slot_busy(name, provider, True)
        try:
            summary = self._agent.ask(compaction_prompt(messages)).strip()
            if not summary or not isinstance(self._agent, ResumeMemoryStore):
                raise RuntimeError("引き継ぎ要約を保存できませんでした")
            self._agent.save_resume_memory(summary)
            self._agent.reset_current()
            self._dashboard.add_notification(
                "会話を引き継ぎ", f"{name} の要約を保存し、新しいセッションを準備しました。", source="ARGOS"
            )
        except Exception as exc:
            log.exception("会話履歴の引き継ぎに失敗しました")
            self._report_error("会話引き継ぎ", exc)
        finally:
            self._dashboard.set_slot_busy(name, provider, False)
