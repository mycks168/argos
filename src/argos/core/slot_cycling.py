"""母艦の操作（2回押し・巻き戻しキー）で会話スロットを巡回し、切り替えを声で知らせる。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.slot_announcer import SlotAnnouncer
from argos.core.slot_lookup import previous_cycle_slot
from argos.core.speech_controller import SpeechController
from argos.core.speech_route import SpeechRoute
from argos.hardware.audio import AudioPlayer
from argos.services.agent.client import AgentClient

log = logging.getLogger(__name__)


class SlotSwitchAnnouncement:
    """最後に選んだスロットだけを案内し、取り消されていなければ未読応答を読む。"""

    def __init__(self, speech: SpeechController, shutdown: threading.Event, start_pending: Callable[[], None]) -> None:
        """読み上げ・停止の印と、未読応答を読み始める操作を受け取る。"""
        self._speech = speech
        self._shutdown = shutdown
        self._start_pending = start_pending

    def announce(self, name: str, should_cancel: Callable[[], bool]) -> None:
        """切り替えたスロットの名前を読み上げ、続けて未読応答を読む。"""

        def is_cancelled() -> bool:
            """次の操作または終了で案内を無効にする。"""
            return should_cancel() or self._shutdown.is_set()

        self._speech.speak_status(f"{name}に切り替えました", should_cancel=is_cancelled)
        if not is_cancelled():
            self._start_pending()


@dataclass(frozen=True)
class SlotCyclerParts:
    """スロットの巡回で使う部品。"""

    settings: Settings
    agent: AgentClient
    speech_route: SpeechRoute
    announcer: SlotAnnouncer
    audio: AudioPlayer


class SlotCycler:
    """PTT の巡回対象のスロットを、次・前へ切り替える。"""

    def __init__(
        self, parts: SlotCyclerParts, sync_agent_display: Callable[[], None], set_ready_or_locked: Callable[[], None]
    ) -> None:
        """部品と、切り替えたあとの表示を整える操作を受け取る。"""
        self._parts = parts
        self._sync_agent_display = sync_agent_display
        self._set_ready_or_locked = set_ready_or_locked

    def next_slot(self) -> None:
        """ダブルクリックでエージェントスロットを切り替える。"""
        self._parts.speech_route.use_mothership()
        self._stop_announcements()
        self._finish_switch(self._parts.agent.next_slot(), "エージェントスロット切替")

    def previous_slot(self) -> None:
        """PTT巡回対象のうち前の会話スロットへ切り替える。"""
        parts = self._parts
        parts.speech_route.use_mothership()
        previous = previous_cycle_slot(parts.settings, parts.agent.current_name, parts.agent.current_provider)
        if previous is None:
            return
        self._stop_announcements()
        self._finish_switch(parts.agent.select_slot(previous.name, previous.provider), "エージェントスロット逆順切替")

    def _stop_announcements(self) -> None:
        """前の切り替えの案内と、鳴っている音を止める。"""
        self._parts.announcer.cancel()
        self._parts.audio.cancel()

    def _finish_switch(self, name: str, label: str) -> None:
        """切り替えを画面に反映し、案内を頼む。"""
        self._sync_agent_display()
        self._set_ready_or_locked()
        log.info("%s: %s", label, name)
        self._parts.announcer.request(name)
