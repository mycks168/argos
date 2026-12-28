"""高速振り分け。画面の操作のように ARGOS だけで片付く発話を、エージェントへ渡さずにツールで片付ける。"""

from __future__ import annotations

import datetime
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.agent_prompt import format_local_turns
from argos.core.speech_controller import SpeechController
from argos.core.status_controller import StatusController
from argos.router.fast_router import FastRouter, RouteDecision
from argos.router.registry import ToolRegistry
from argos.router.tool_spec import ToolError, ToolResult
from argos.services.agent.client import AgentClient
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

# ツールが失敗したときに、ログへ残す標準エラーの長さ（文字数）。
TOOL_STDERR_LOG_CHARS = 300


class LocalTurns:
    """ARGOSだけで済ませた会話（時刻, 発話, 返事）。次にエージェントへ頼むとき、会話履歴として付ける。

    エージェントはその会話を知らないため。付けたら空にする（次の依頼へは持ち越さない）。
    """

    def __init__(self, limit: int) -> None:
        """残す会話の数を受け取る。0 以下なら残さない。"""
        self._limit = limit
        self._turns: list[tuple[datetime.datetime, str, str]] = []
        self._lock = threading.Lock()

    def add(self, text: str, reply: str) -> None:
        """片付けた会話を、決めた数まで残す。"""
        with self._lock:
            self._turns.append((datetime.datetime.now(), text, reply))
            del self._turns[: -max(1, self._limit)]

    def prefix(self, prompt: str) -> str:
        """残っている会話を、時刻付きの会話履歴として依頼の前に付け、空にする。"""
        if self._limit <= 0:
            return prompt
        with self._lock:
            turns, self._turns = self._turns, []
        if not turns:
            return prompt
        return format_local_turns(turns, datetime.datetime.now()) + prompt


@dataclass(frozen=True)
class FastRouteParts:
    """高速振り分けで使う部品。router が None なら振り分けない。"""

    settings: Settings
    agent: AgentClient
    router: FastRouter | None
    tools: ToolRegistry
    dashboard: DashboardState
    speech: SpeechController
    status: StatusController
    local_turns: LocalTurns
    save_history: Callable[[], None]
    start_pending_response: Callable[[], None]


@dataclass(frozen=True)
class ToolAnswer:
    """ツールが片付けた返事。has_switched_slot は、ツールが会話スロットを切り替えたか。"""

    reply: str
    has_switched_slot: bool


@dataclass(frozen=True)
class _ToolCall:
    """振り分けで選ばれた、すぐに実行してよいツールの呼び出し。"""

    name: str
    args: dict[str, str]


def _log_decision(label: str, text: str, decision: RouteDecision) -> None:
    """振り分けの判断をログに残す。"""
    log.info("%s: %s → %s %s (%.0fms, %s)", label, text, decision.tool or "エージェント",
             json.dumps(decision.args, ensure_ascii=False), decision.elapsed_ms, decision.reason)


class FastRoute:
    """発話をツールで片付けられるか決め、片付けたら返事を読み上げる。"""

    def __init__(self, parts: FastRouteParts) -> None:
        """部品を受け取る。"""
        self._parts = parts

    def route(self, text: str, generation: int, discard_first_reply: Callable[[], None] | None) -> bool:
        """ツールが片付けたら、返事を母艦で読み上げて True を返す。それ以外は False（エージェントへ渡す）。"""
        asked_slot = self._current_slot()
        answer = self.answer(text, generation)
        if answer is None:
            return False
        if discard_first_reply is not None:
            discard_first_reply()
        # 切り替えたあとでも、返事は頼んだ発話と同じスロットの履歴に並べる。
        self._parts.dashboard.add_message_to_slot(*asked_slot, "assistant", answer.reply)
        self._parts.save_history()
        self._parts.speech.speak_status(answer.reply)
        self._parts.status.finish(generation)
        if answer.has_switched_slot:
            self._parts.start_pending_response()
        return True

    def _current_slot(self) -> tuple[str, str]:
        """今のスロットの名前と provider を返す。"""
        return self._parts.agent.current_name, self._parts.agent.current_provider

    def answer(self, text: str, generation: int) -> ToolAnswer | None:
        """高速振り分けでツールが片付けたら、その返事を返す。それ以外は None（エージェントへ渡す）。

        shadow モードでは判断を別スレッドで記録するだけで、必ず None を返す（待たせない）。
        エージェントは振り分けを知らないので、失敗したときは何も付けずにそのまま渡す。
        返事をどこに出すかは呼び出し側が決める。
        """
        router = self._parts.router
        if router is None or not self._is_active(text):
            return None
        call = self._display_tool_call(router, text)
        slot_before = self._current_slot()
        result = self._run(call, generation) if call is not None else None
        if result is None:
            return None
        self._parts.local_turns.add(text, result.reply)
        return ToolAnswer(result.reply, self._current_slot() != slot_before)

    def _is_active(self, text: str) -> bool:
        """実際に振り分けるモードか返す。様子見モードなら、判断だけを別スレッドで記録する。"""
        if self._parts.settings.router.mode == "active":
            return True
        threading.Thread(target=self.log_shadow_route, args=(text,), name="router-shadow", daemon=True).start()
        return False

    def log_shadow_route(self, text: str) -> None:
        """様子見モード：振り分けの判断だけをログに残す（実行しない）。"""
        router = self._parts.router
        if router is None:
            return
        _log_decision("振り分け（様子見）", text, router.decide(text))

    def _display_tool_call(self, router: FastRouter, text: str) -> _ToolCall | None:
        """振り分けで選ばれたツールが、その場で実行してよいもの（safety: display）なら、その呼び出しを返す。"""
        decision = router.decide(text)
        _log_decision("振り分け", text, decision)
        if decision.tool is None:
            return None
        try:
            spec = router.spec(decision.tool)
        except ToolError:
            return None
        if spec.safety != "display":
            log.info("その場で実行してよいと書かれていないツールのため、エージェントへ渡します: %s (safety=%s)", spec.name, spec.safety)
            return None
        return _ToolCall(spec.name, decision.args)

    def _run(self, call: _ToolCall, generation: int) -> ToolResult | None:
        """ツールを実行し、成功した結果を返す。実行できないか失敗したら None。"""
        self._parts.status.set(generation, "thinking")
        try:
            result = self._parts.tools.run(call.name, call.args)
        except ToolError as exc:
            log.warning("ツールを実行できませんでした: %s: %s", call.name, exc)
            return None
        if not result.ok:
            log.warning("ツールが失敗したため、エージェントへ渡します: %s %s", call.name, result.stderr[-TOOL_STDERR_LOG_CHARS:])
            return None
        return result
