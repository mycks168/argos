"""端末やほかの画面からの、会話スロットの一覧・切り替え・履歴の操作。"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass

from argos.config.agent_slot import runtime_slot_key
from argos.config.settings import Settings, resolve_agent_slot_model
from argos.core.slot_announcer import SlotAnnouncer
from argos.core.slot_lookup import find_slot, previous_cycle_slot, public_slots, slot_model, usage_provider
from argos.core.speech_controller import SpeechController
from argos.core.status_controller import StatusController
from argos.core.terminal_stream_turn import TurnEvent
from argos.hardware.audio import AudioPlayer
from argos.services.agent.client import AgentClient
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SlotSwitchParts:
    """スロットの切り替えで使う部品。"""

    settings: Settings
    agent: AgentClient
    status: StatusController
    slot_announcer: SlotAnnouncer
    audio: AudioPlayer
    speech: SpeechController
    dashboard: DashboardState


@dataclass(frozen=True)
class SlotSwitchHooks:
    """スロットを切り替えたあとに呼ぶ、ARGOS 側の操作。"""

    sync_agent_display: Callable[[], None]
    set_ready_or_locked: Callable[[], None]
    start_pending_response: Callable[[], None]
    take_pending_response: Callable[[], str]


def audio_event(wav_data: bytes) -> TurnEvent:
    """WAV の音声を、端末へ送るイベントにする。"""
    return {"event": "audio", "format": "wav", "data": base64.b64encode(wav_data).decode("ascii")}


class TerminalSlots:
    """端末から会話スロットを見て、切り替え、未読の応答を受け取る。"""

    def __init__(self, parts: SlotSwitchParts, hooks: SlotSwitchHooks) -> None:
        """部品と、切り替えたあとに呼ぶ操作を受け取る。"""
        self._parts = parts
        self._hooks = hooks

    def list_slots(self) -> TurnEvent:
        """PiZero端末向けにエージェントスロット一覧と現在スロットを返す。"""
        settings = self._parts.settings
        current_name = self._parts.agent.current_name
        current_provider = self._parts.agent.current_provider
        slots = [
            {
                "name": slot.name,
                "provider": slot.provider,
                "type": slot.slot_type,
                "execution_mode": slot.execution_mode,
                "model": resolve_agent_slot_model(settings, slot),
                "usage_provider": usage_provider(settings, slot.name, slot.provider),
                "active": slot.name == current_name and slot.provider == current_provider,
            }
            for slot in public_slots(settings)
        ]
        current = {
            "name": current_name,
            "provider": current_provider,
            "model": slot_model(settings, current_name, current_provider),
        }
        return {"slots": slots, "current": current}

    def next_slot(self, *, leaves_unread: bool = False) -> TurnEvent:
        """PiZero端末のダブルクリックに対応して次のスロットへ巡回切替する。

        スロットは母艦・ダッシュボード・端末で共有するため、切替は目の前の端末にも
        反映する。母艦側では切替を案内せず、表示だけ更新して切替後の現在スロットを返す。
        ``leaves_unread`` が真なら、未読応答を母艦で読まずに残す（端末へ返すため）。
        """
        self._parts.status.invalidate()
        name = self._parts.agent.next_slot()
        self._complete_switch(leaves_unread=leaves_unread)
        log.info("端末操作でエージェントスロット切替: %s", name)
        return self.list_slots()

    def previous_slot(self, *, leaves_unread: bool = False) -> TurnEvent:
        """端末の前スロット操作に対応して、PTT巡回対象のうち前のスロットへ切り替える。

        次スロットと同じく母艦側では切替を案内せず、切替後の現在スロットを返す。
        """
        agent = self._parts.agent
        previous = previous_cycle_slot(self._parts.settings, agent.current_name, agent.current_provider)
        if previous is None:
            return self.list_slots()
        return self.select_slot(previous.name, previous.provider, leaves_unread=leaves_unread)

    def select_slot(self, name: str, provider: str, *, leaves_unread: bool = False) -> TurnEvent:
        """端末操作で指定されたエージェントスロットへ切り替える。"""
        slot = find_slot(self._parts.settings, name.strip(), provider.strip())
        if slot is not None and slot.is_private:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        selected = self._parts.agent.select_slot(name.strip(), provider.strip())
        self._parts.status.invalidate()
        self._complete_switch(leaves_unread=leaves_unread)
        log.info("端末操作でエージェントスロット選択: %s (%s)", selected, provider)
        return self.list_slots()

    def select_slot_quietly(self, name: str, provider: str) -> TurnEvent:
        """指定スロットへ切り替え、未読応答はどこでも鳴らさずに未読の印だけ消す。

        結果を音で受け取らない呼び出し元（ほかの ARGOS など）向け。選んだ側が履歴で応答を見る。
        """
        listing = self.select_slot(name, provider, leaves_unread=True)
        self._hooks.take_pending_response()
        return listing

    def slot_history(self, name: str, provider: str) -> TurnEvent:
        """Argos間同期向けに指定スロットの会話履歴を返す。"""
        slot = find_slot(self._parts.settings, name, provider)
        if slot is None or slot.is_private:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        return {"messages": self._parts.dashboard.slot_messages(name, provider)}

    def _complete_switch(self, *, leaves_unread: bool) -> None:
        """端末からの切替後に表示状態と未読応答を現在スロットへ同期する。

        端末が案内を受け取るときは、未読応答を母艦で読まずに残し、端末へ返す側に任せる。
        """
        self._parts.slot_announcer.cancel()
        self._parts.audio.cancel()
        self._hooks.sync_agent_display()
        self._hooks.set_ready_or_locked()
        if not leaves_unread:
            self._hooks.start_pending_response()

    def _current_slot_key(self) -> str:
        """今のスロットのキーを返す。"""
        return runtime_slot_key(self._parts.agent.current_name, self._parts.agent.current_provider)

    def switch_slot_events(self, is_next: bool, want_audio: bool) -> Iterator[TurnEvent]:
        """端末からスロットを切り替え、切替の案内と未読応答を端末で鳴らすイベントとして返す。

        ボタンを押した端末の利用者に聞かせるため、母艦のスピーカーでは鳴らさない。
        """
        switch = self.next_slot if is_next else self.previous_slot
        listing = switch(leaves_unread=True)
        announcement = f"{self._parts.agent.current_name}に切り替えました"
        yield {"event": "slot", "text": announcement, **listing}
        yield from self._unread_response_events(announcement, self._current_slot_key(), want_audio)

    def select_slot_events(self, name: str, provider: str, want_audio: bool) -> Iterator[TurnEvent]:
        """画面で選んだスロットへ切り替え、未読応答を選んだ画面で鳴らすイベントとして返す。

        選んだ利用者に聞かせるため、母艦のスピーカーや通知の受け口では鳴らさない。
        利用者は画面で選び先を見ているので、切替の案内は付けない。
        """
        listing = self.select_slot(name, provider, leaves_unread=True)
        yield {"event": "slot", "text": "", **listing}
        yield from self._unread_response_events("", self._current_slot_key(), want_audio)

    def _unread_response_events(self, announcement: str, slot_key: str, want_audio: bool) -> Iterator[TurnEvent]:
        """現在スロットの未読応答を取り出し、文と音声のイベントで返す。未読の印はここで消す。"""
        response = yield from self._announce_with_unread(announcement, slot_key, want_audio)
        yield {"event": "done", "text": response}

    def spoken_switch_events(self, announcement: str, want_audio: bool) -> Generator[TurnEvent, None, str]:
        """声の依頼で切り替えたあと、切り替え先・案内・未読応答を端末へ返す。戻り値は未読応答の本文。

        画面は声をスロットごとに溜めて鳴らすので、案内より先に切り替え先（slot）を知らせる。
        """
        yield {"event": "slot", "text": announcement, **self.list_slots()}
        yield {"event": "text", "delta": announcement}
        return (yield from self._announce_with_unread(announcement, self._current_slot_key(), want_audio))

    def _announce_with_unread(self, announcement: str, slot_key: str, want_audio: bool) -> Generator[TurnEvent, None, str]:
        """案内の声と、取り出した未読応答の文と声を返す。戻り値は未読応答の本文。"""
        response = self._hooks.take_pending_response()
        if want_audio:
            yield from self._slot_audio_events(announcement, response, slot_key)
        elif response:
            yield {"event": "text", "delta": response}
        return response

    def _slot_audio_events(self, announcement: str, response: str, slot_key: str) -> Iterator[TurnEvent]:
        """案内の音声に続けて、未読応答の本文と文ごとの音声を返す。ミュート中は本文だけを返す。"""
        speech = self._parts.speech
        if speech.is_muted():
            if response:
                yield {"event": "text", "delta": response}
            return
        wav_data = speech.synthesize_status_audio(announcement, slot_key) if announcement else None
        if wav_data is not None:
            yield audio_event(wav_data)
        if not response:
            return
        for kind, payload in speech.synthesize_response_stream([response], slot_key):
            if kind == "text":
                yield {"event": "text", "delta": str(payload)}
            elif isinstance(payload, (bytes, bytearray)):
                yield audio_event(bytes(payload))
