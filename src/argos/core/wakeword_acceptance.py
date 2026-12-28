"""ウェイクワードの後の発話が、ARGOS への呼びかけかを確かめ、学習用の候補を残す。"""

from __future__ import annotations

import logging
import wave
from collections.abc import Callable

from argos.config.settings import Settings
from argos.config.wakeword_verify import WakewordVerifyMode
from argos.core.utterance_flags import UtteranceFlags
from argos.services.dashboard.state import DashboardState
from argos.services.wakeword import (
    save_false_positive_candidate,
    save_positive_candidate,
)
from argos.services.wakeword.addressing import (
    OllamaAddressingJudge,
    last_conversation_turn,
)
from argos.services.wakeword.verification import (
    AcceptedUtterance,
    RejectedUtterance,
    check_wakeword_utterance,
)

log = logging.getLogger(__name__)


class WakewordAcceptance:
    """録った発話を会話へ渡してよいかを決め、呼びかけの正例・誤検知を学習用に残す。"""

    def __init__(
        self,
        settings: Settings,
        dashboard: DashboardState,
        judge: OllamaAddressingJudge | None,
        flags: UtteranceFlags,
        detected_score: Callable[[], float | None],
    ) -> None:
        """設定・表示先・話しかけの判定器・録音の印と、直前の検知のスコアを返す関数を受け取る。"""
        self._settings = settings
        self._dashboard = dashboard
        self._judge = judge
        self._flags = flags
        self._detected_score = detected_score

    def has_heard_request(self, transcript: str, followup: bool) -> bool:
        """用件まで聞き取れたかを返す。空と、呼びかけだけのときは False。話しかけかどうかは確かめない。"""
        if followup or not transcript:
            return bool(transcript)
        return self._check_utterance(transcript) != RejectedUtterance("wakeword_only")

    def accepted_text(self, wav_path: str, transcript: str, followup: bool, level: float) -> str | None:
        """会話へ渡す本文を返す。呼びかけでない・会話の続きでないなら None。"""
        if followup:
            return self._accepted_followup_text(transcript)
        return self._accepted_wakeword_text(wav_path, transcript, level)

    def _accepted_followup_text(self, transcript: str) -> str | None:
        """追いかけ受付の発話を、会話の続きなら返す。

        追いかけ受付ではウェイクワードを言っていないため、呼びかけの確かめと除去は行わない。
        応答のあとに家族へ返した言葉を、依頼として拾わない。呼びかけを含まないので候補にもしない。
        """
        if self._settings.wakeword.verify == "intent" and not self.continues_conversation(transcript):
            log.info("追いかけ受付の発話はARGOSとの会話の続きではないため破棄します")
            return None
        return transcript

    def _accepted_wakeword_text(self, wav_path: str, transcript: str, level: float) -> str | None:
        """呼びかけを確かめ、呼びかけを除いた本文を返す。確かめられなければ None。"""
        checked = self._check_utterance(transcript)
        if isinstance(checked, RejectedUtterance):
            self.reject(wav_path, checked.reason, level)
            return None
        if checked.is_verified:
            # 話題に出しただけの「アルゴス」も、音としては本物の呼びかけなので正例にする
            log.info("文字起こしで呼びかけを確かめました: near_sound=%s", checked.is_near_sound)
            self.save_positive(wav_path)
        if self._verify_mode() == "intent" and not self.is_addressed(checked.transcript):
            log.info("ARGOSへの話しかけではないため、ウェイクワードの検知を破棄します")
            return None
        return checked.text

    def _verify_mode(self) -> WakewordVerifyMode:
        """呼びかけの確かめ方を返す。PTT で録音を続けたなら、話す意思がはっきりしているので確かめない。"""
        return "off" if self._flags.confirmed_by_ptt.is_set() else self._settings.wakeword.verify

    def _check_utterance(self, transcript: str) -> AcceptedUtterance | RejectedUtterance:
        """文字起こしに、呼びかけと用件があるかを確かめる。"""
        return check_wakeword_utterance(transcript, self._settings.wakeword.aliases, self._verify_mode())

    def is_addressed(self, transcript: str) -> bool:
        """発話がARGOSへの話しかけかを判定する。判定できなかったときは受け付ける。

        判定のLLMが止まっていても、呼びかけには応答できるようにするため。
        """
        judge = self._judge
        if judge is None:
            return True
        decision = judge.judge(transcript)
        log.info(
            "話しかけの判定: addressed=%s reason=%s elapsed=%.0fms",
            decision.is_addressed,
            decision.reason,
            decision.elapsed_ms,
        )
        return decision.is_addressed is not False

    def continues_conversation(self, transcript: str) -> bool:
        """応答直後の発話が、直前のやりとりの続きかを判定する。判定できなかったときは受け付ける。"""
        judge = self._judge
        if judge is None:
            return True
        previous = last_conversation_turn(self._dashboard.snapshot()["messages"])
        if previous is None:
            return True
        decision = judge.judge_followup(previous, transcript)
        log.info(
            "会話の続きの判定: continues=%s reason=%s elapsed=%.0fms",
            decision.is_addressed,
            decision.reason,
            decision.elapsed_ms,
        )
        return decision.is_addressed is not False

    def reject(self, wav_path: str, reason: str, rms: float) -> None:
        """呼びかけを確かめられなかった発話を破棄し、誤検知の候補として残す。

        呼びかけが無いときは、テレビや会話への誤反応なので、読み上げも通知もせずに待機へ戻す。
        """
        # 文字起こしの本文は家族や仕事の会話を含むため、ログに出さない
        log.info("ウェイクワードの検知を破棄します: reason=%s RMS=%.1f", reason, rms)
        self.save_false_positive(wav_path, reason, rms)
        if reason == "wakeword_only":
            self._dashboard.add_error_notification("文字起こし", "呼びかけ以外の音声を認識できませんでした。")

    def save_false_positive(self, wav_path: str, reason: str, rms: float) -> None:
        """破棄したウェイクワード録音を再学習候補として退避する。"""
        if not self._settings.wakeword.false_positive_capture:
            return
        try:
            saved_dir = save_false_positive_candidate(
                wav_path, self._settings.wakeword.false_positive_dir, reason=reason, rms=rms
            )
            log.info("ウェイクワード誤検知候補を保存しました: %s", saved_dir)
        except (OSError, ValueError) as exc:
            log.warning("ウェイクワード誤検知候補を保存できませんでした: %s", exc)

    def save_positive(self, wav_path: str) -> None:
        """呼びかけと確かめた録音の検知直前の音声を、正例の候補として退避する。"""
        if not self._settings.wakeword.positive_capture:
            return
        try:
            saved_dir = save_positive_candidate(
                wav_path,
                self._settings.wakeword.false_positive_dir,
                pre_roll_seconds=self._settings.wakeword.pre_roll_seconds,
                score=self._detected_score(),
            )
            log.info("ウェイクワード正例候補を保存しました: %s", saved_dir)
        except (OSError, ValueError, EOFError, wave.Error) as exc:
            log.warning("ウェイクワード正例候補を保存できませんでした: %s", exc)
