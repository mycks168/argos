"""相槌を鳴らしてよいかの判定と、よく使う相槌の作り置き。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.backchannel_player import BackchannelPlayer
from argos.core.speech_controller import SpeechController
from argos.core.utterance_flags import UtteranceFlags
from argos.hardware.audio import AudioPlayer
from argos.services.dashboard.state import DashboardState

log = logging.getLogger(__name__)

# 相槌を鳴らしてよい、録音中の状態。
LISTENING_STATUS_CODES = ("listening", "auth_listening")


@dataclass(frozen=True)
class BackchannelGate:
    """いま相槌を鳴らしてよいかを決める。録音中で、ほかの音を鳴らしていないときだけ鳴らす。"""

    settings: Settings
    speech: SpeechController
    audio: AudioPlayer
    flags: UtteranceFlags
    dashboard: DashboardState

    def can_play(self) -> bool:
        """いま相槌を鳴らしてよいか判定する。鳴らせない理由はログに残す。"""
        reason = self.block_reason()
        if reason:
            log.info("相槌を鳴らせません: %s", reason)
            return False
        return True

    def block_reason(self) -> str:
        """相槌を鳴らせない理由を返す。鳴らせるときは空文字を返す。"""
        checks: tuple[tuple[Callable[[], bool], str], ...] = (
            (lambda: self.settings.dry_run, "dry_run"),
            (self.speech.is_muted, "ミュート中"),
            (lambda: self.audio.is_held, "他アプリの音声を優先して保留中"),
            (lambda: self.audio.is_playing, "ほかの音を再生中"),
            (self.flags.awaiting_verification.is_set, "呼びかけを確かめる前"),
        )
        for is_blocked, reason in checks:
            if is_blocked():
                return reason
        status = self.dashboard.status_code()
        if status not in LISTENING_STATUS_CODES:
            return f"録音中ではない（status={status}）"
        return ""


def prewarm_backchannel(
    settings: Settings, backchannel: BackchannelPlayer, speech: SpeechController, *, is_streaming: bool
) -> None:
    """よく使う相槌を、起動時にバックグラウンドで合成しておく。相槌を使わない設定なら何もしない。"""
    if not is_streaming or settings.dry_run or not backchannel.enabled:
        return
    speakers = (
        speech.current_speaker_id(),
        settings.voicevox.speaker,
        *(slot.voicevox_speaker for slot in settings.agent.slots if slot.voicevox_speaker is not None),
    )
    threading.Thread(
        target=backchannel.prewarm,
        args=(tuple(dict.fromkeys(settings.stt.gateway_backchannel_phrases)), tuple(dict.fromkeys(speakers))),
        name="backchannel-prewarm",
        daemon=True,
    ).start()
