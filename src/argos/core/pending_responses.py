"""後から届いた応答（未読応答）と通知の音を、最後に音声で操作された1か所で鳴らす。"""

from __future__ import annotations

import base64
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.agent_slot import runtime_slot_key
from argos.core.pending_speech import PendingSlotSpeech
from argos.core.speech_controller import SpeechController
from argos.core.speech_route import SpeechRoute, TerminalNoticeHub
from argos.core.status_controller import StatusController
from argos.services.agent.client import AgentClient
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)


def notice_event(text: str, wav_data: bytes) -> dict[str, object]:
    """端末の通知ストリームへ送る知らせを作る。"""
    return {"event": "notice", "text": text, "format": "wav", "data": base64.b64encode(wav_data).decode("ascii")}


@dataclass(frozen=True)
class PendingResponseParts:
    """未読応答を鳴らすのに使う部品。"""

    agent: AgentClient
    dashboard: DashboardState
    pending: PendingSlotSpeech
    speech: SpeechController
    status: StatusController
    route: SpeechRoute
    notices: TerminalNoticeHub


class PendingResponses:
    """今のスロットの未読応答を取り出し、母艦か端末で鳴らす。"""

    def __init__(self, parts: PendingResponseParts) -> None:
        """部品を受け取る。"""
        self._parts = parts
        # 読み上げているスレッド。テストと停止の待ち合わせで参照する。
        self.thread: threading.Thread | None = None

    def _current_slot_key(self) -> str:
        """今のスロットのキーを返す。"""
        agent = self._parts.agent
        return runtime_slot_key(agent.current_name, agent.current_provider)

    def take(self) -> str:
        """現在スロットの未読応答を取り出し、未読表示を解除する。なければ空文字を返す。"""
        agent = self._parts.agent
        response = self._parts.pending.take(self._current_slot_key())
        if response:
            self._parts.dashboard.set_slot_unread(agent.current_name, agent.current_provider, False)
        return response

    def play_notice(self, wav_data: bytes, text: str = "") -> bool:
        """通知の音声を、最後に音声で操作された端末で鳴らす。

        端末へ送ったときは再生の完了を待たない。端末がつながっていなければ母艦でも
        鳴らさない（利用者が母艦の前にいないため。通知欄には残り、端末がすぐつなぎ直せばそこで鳴る）。どちらも読み直しはしないのでTrueを返す。
        """
        if not self._parts.route.is_terminal():
            return self._parts.speech.play_notice_audio(wav_data, text)
        if self._parts.notices.publish(notice_event(text, wav_data)) == 0:
            log.info("端末が通知ストリームにつながっていないため、つなぎ直すまで通知を鳴らしません: %s", text)
        return True

    def send_notice_to_terminal(self, wav_data: bytes, text: str = "") -> bool:
        """最後に音声で操作されたのが端末なら、知らせの音声を端末へ送る。送れたら True。

        False のときは、呼び出し元が母艦で鳴らす。タイマーや場所の知らせは、端末がつながっていなくても
        どこかで鳴らし、聞き逃しを防ぐため。
        """
        return self._parts.route.is_terminal() and self._parts.notices.publish(notice_event(text, wav_data)) > 0

    def start(self) -> None:
        """現在スロットの未読応答を、PTT処理を塞がないよう別スレッドで読み上げる。"""
        if self._parts.route.is_terminal():
            self._send_to_terminal()
            return
        slot_key = self._current_slot_key()
        response = self.take()
        if response:
            self._start_thread(self._speak, response, slot_key)

    def _send_to_terminal(self) -> None:
        """現在スロットの未読応答を、端末の通知ストリームへ送る。

        端末がつながっていなければ、未読のまま残す（そのスロットへ切り替えたときに読む）。
        """
        agent = self._parts.agent
        if not self._parts.notices.has_listeners():
            self._parts.dashboard.set_slot_unread(agent.current_name, agent.current_provider, True)
            return
        slot_key = self._current_slot_key()
        response = self.take()
        if response:
            self._start_thread(self.publish_to_terminal, response, slot_key)

    def _start_thread(self, target: Callable[[str, str], None], response: str, slot_key: str) -> None:
        """応答を鳴らす処理を別スレッドで始める。"""
        self.thread = threading.Thread(target=target, args=(response, slot_key), daemon=True)
        self.thread.start()

    def publish_to_terminal(self, response: str, slot_key: str) -> None:
        """応答を文ごとに合成し、通知として端末へ送る。最初の知らせだけに応答の全文を付ける。

        ミュート中は端末でも鳴らさないため、合成せずに送らない（応答は画面の履歴に残る）。
        """
        if self._parts.speech.is_muted():
            log.info("ミュート中のため、未読応答を端末へ送りません")
            return
        text = response
        for kind, payload in self._parts.speech.synthesize_response_stream([response], slot_key):
            if kind == "audio" and isinstance(payload, (bytes, bytearray)):
                self._parts.notices.publish(notice_event(text, bytes(payload)))
                text = ""

    def _speak(self, response: str, slot_key: str) -> None:
        """未読応答を通常応答と同じチャンク分割とキャンセル制御で読み上げる。"""
        token = self._parts.status.current_generation()
        try:
            self._parts.speech.speak_response_stream([response], slot_key=slot_key)
        finally:
            self._parts.status.finish(token)
