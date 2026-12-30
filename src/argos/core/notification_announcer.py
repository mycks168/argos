"""外部から届いた通知（タイマー・リマインダーなど）を、最後に使われた端末の通知音と読み上げで知らせる。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from argos.config.settings import Settings
from argos.core.speech_controller import SpeechController
from argos.hardware.audio import AudioPlayer
from argos.services.dashboard.state import DashboardState
from argos.services.startup import build_alarm_sound, build_startup_chime

log = logging.getLogger(__name__)

# ほかの読み上げが終わるのを待つときの、確かめる間隔（秒）。
AUDIO_WAIT_POLL_SECONDS = 0.2


@dataclass(frozen=True)
class AnnouncementOutputs:
    """通知を知らせる先（画面の表示・音・読み上げ）。"""

    dashboard: DashboardState
    audio: AudioPlayer
    speech: SpeechController
    # 最後に使われたのが端末なら、音声を端末へ送る（引数は音声と文）。送れたら True を返し、母艦では鳴らさない。
    send_to_terminal: Callable[[bytes, str], bool]


class NotificationAnnouncer:
    """外部表示イベントのうち、音や読み上げを求める通知を知らせる。"""

    def __init__(
        self,
        settings: Settings,
        outputs: AnnouncementOutputs,
        shutdown: threading.Event,
        report_error: Callable[[str, Exception], None],
    ) -> None:
        """設定・表示状態と音の出口・停止の印・エラーの知らせ先を受け取る。"""
        self._settings = settings
        self._dashboard = outputs.dashboard
        self._audio = outputs.audio
        self._speech = outputs.speech
        self._send_to_terminal = outputs.send_to_terminal
        self._shutdown = shutdown
        self._report_error = report_error

    def on_event(self, payload: Mapping[str, object]) -> None:
        """外部表示イベントに応じて、通知音や読み上げを別スレッドで始める。"""
        if payload.get("type") != "notification":
            return
        if not payload.get("sound") and not payload.get("speak"):
            return
        threading.Thread(target=self.announce, args=(payload,), daemon=True).start()

    def announce(self, payload: Mapping[str, object]) -> None:
        """外部通知を音と音声で知らせる。"""
        self._dashboard.wake_display()
        self._wait_for_audio()
        if payload.get("sound") and not self._settings.dry_run:
            self._play_sound(payload.get("sound"))
        if payload.get("speak"):
            title = str(payload.get("title", "")).strip()
            text = str(payload.get("text", "")).strip()
            phrase = "。".join(part for part in (title, text) if part)
            if phrase:
                self._wait_for_audio()
                self._speech.speak_status(phrase, send_elsewhere=self._send_to_terminal)

    def _play_sound(self, sound: object) -> None:
        """通知音を鳴らす。"alarm" はタイマーなど気づいてほしい通知のアラーム音、それ以外は通知のジングル。"""
        try:
            rate = self._settings.voicevox.sample_rate
            wav_data = build_alarm_sound(rate) if sound == "alarm" else build_startup_chime(rate)
            if self._speech.is_muted() or not self._send_to_terminal(wav_data, ""):
                self._audio.play_wav(wav_data)
        except Exception as exc:
            log.exception("通知音の再生に失敗しました")
            self._report_error("通知音", exc)

    def _wait_for_audio(self) -> None:
        """通知音声が他の読み上げと重ならないよう、再生中なら待つ。"""
        while not self._shutdown.is_set() and self._audio.is_playing:
            time.sleep(AUDIO_WAIT_POLL_SECONDS)
