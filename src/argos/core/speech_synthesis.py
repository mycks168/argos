"""読み上げる文の正規化と、VOICEVOX・Kokoro による音声の合成。

VOICEVOX を優先し、未設定か失敗したときは Kokoro で作る。合成した音声はキャッシュに残す。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from argos.config.settings import Settings

if TYPE_CHECKING:
    from argos.services.tts.cache import TTSCacheManager
    from argos.services.tts.filter import TtsFilterClient
    from argos.services.tts.kokoro import KokoroClient
    from argos.services.tts.voicevox import VoicevoxClient

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TtsEngines:
    """読み上げの文を整え、音声にするための外部の部品。"""

    tts_filter: TtsFilterClient
    voicevox: VoicevoxClient
    kokoro: KokoroClient
    cache: TTSCacheManager


@dataclass(frozen=True)
class SlotVoices:
    """スロットごとの VOICEVOX の話者。スロットの指定がなければ、今のスロットの話者を使う。"""

    speakers_by_slot_key: dict[str, int]
    default_speaker: int
    current_slot_key: Callable[[], str]

    def speaker_for(self, slot_key: str = "") -> int:
        """指定スロットまたは現在スロットの話者 ID を返す。"""
        key = slot_key or self.current_slot_key()
        return self.speakers_by_slot_key.get(key, self.default_speaker)

    def known_speaker_ids(self) -> set[int]:
        """スロットごとの話者 ID と、既定の話者 ID をまとめて返す。"""
        return {*self.speakers_by_slot_key.values(), self.default_speaker}


class SpeechSynthesizer:
    """読み上げる文を整え、音声（WAV）にする。"""

    def __init__(
        self,
        settings: Settings,
        engines: TtsEngines,
        voices: SlotVoices,
        report_error: Callable[[str, Exception], None],
    ) -> None:
        """設定・合成の部品・話者・エラーの知らせ先を保持する。"""
        self._settings = settings
        self._engines = engines
        self.voices = voices
        self._report_error = report_error

    def normalize(self, text: str) -> str:
        """tts-filter で、読み上げに向いた文へ整える。"""
        return self._engines.tts_filter.normalize(text)

    def synthesize(self, text: str, slot_key: str = "", *, report_errors: bool = True, speaker: int | None = None) -> bytes:
        """VOICEVOXを優先し、未設定または失敗時はKokoroで音声を生成する。

        Kokoroが未導入なら、試さずに飛ばし、使えない理由を1つのエラーにまとめる。
        report_errors=Falseは、エラー通知の読み上げ自身が使うとき用で、失敗を通知にしない
        （通知が通知を呼ぶ循環を防ぐ）。speakerを指定すると、その話者IDで生成する。
        """
        speaker_id = self.voices.speaker_for(slot_key) if speaker is None else speaker
        cached = self._cached(text, speaker_id)
        if cached is not None:
            return cached
        voicevox_error: Exception | None = None
        if self._settings.voicevox.url.strip():
            try:
                return self._remember(text, speaker_id, self._engines.voicevox.synthesize(text, speaker=speaker_id))
            except Exception as exc:
                voicevox_error = exc
                self._report_voicevox_failure(exc, report_errors)
        return self._synthesize_with_kokoro(text, speaker_id, voicevox_error, report_errors)

    def _kokoro_available(self) -> bool:
        """Kokoro が使えるか返す。判断できないときは使えるものとして扱う。"""
        return bool(getattr(self._engines.kokoro, "available", True))

    def _report_voicevox_failure(self, exc: Exception, report_errors: bool) -> None:
        """VOICEVOX の失敗を記録する。Kokoro に切り替えられるときだけ、エラーとして知らせる。"""
        if not self._kokoro_available():
            log.exception("VOICEVOXに失敗しました。Kokoroも未導入のため、音声を作れません")
            return
        log.exception("VOICEVOXに失敗しました。Kokoroへフォールバックします")
        if report_errors:
            self._report_error("VOICEVOX", exc)

    def _synthesize_with_kokoro(
        self, text: str, speaker_id: int, voicevox_error: Exception | None, report_errors: bool
    ) -> bytes:
        """Kokoro で音声を作る。Kokoro が未導入なら、使えない理由をまとめたエラーにする。"""
        if not self._kokoro_available():
            reason = f"VOICEVOXに失敗しました({voicevox_error})" if voicevox_error else "VOICEVOXが未設定です"
            error = RuntimeError(f"{reason}。ローカルのKokoroも未導入のため、音声を作れません。")
            if report_errors:
                self._report_error("音声合成", error)
            raise error
        try:
            return self._remember(text, speaker_id, self._engines.kokoro.synthesize(text))
        except Exception as exc:
            log.exception("Kokoroに失敗しました")
            if report_errors:
                self._report_error("音声合成", exc)
            raise

    def _cached(self, text: str, speaker_id: int) -> bytes | None:
        """キャッシュが有効なら、同じ文と話者で作った音声を返す。"""
        if not self._settings.tts.cache_enabled:
            return None
        return self._engines.cache.get(text, speaker_id)

    def _remember(self, text: str, speaker_id: int, wav_data: bytes) -> bytes:
        """キャッシュが有効なら作った音声を残し、そのまま返す。"""
        if self._settings.tts.cache_enabled:
            self._engines.cache.set(text, speaker_id, wav_data)
        return wav_data
