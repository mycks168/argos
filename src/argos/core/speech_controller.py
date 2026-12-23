"""テキストを音声へ合成して再生する読み上げパイプライン。

ARGOS本体からTTSの配管(tts-filter正規化、VOICEVOX/Kokoroフォールバック、
チャンク分割、キャンセル世代・スロット・ミュートによる中断制御、LCD表示)を
分離する。ArgosApp はこのコントローラへ「状態通知の読み上げ」と
「応答ストリームの読み上げ」を委譲し、録音・認証・監視の調停に専念する。
"""

from __future__ import annotations

import contextlib
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING

from argos.config import Settings
from argos.core.status_controller import StatusController
from argos.services.dashboard.state import DashboardState
from argos.services.response_text import SpeechStreamFilter, text_for_speech
from argos.services.tts.chunker import TextChunker

if TYPE_CHECKING:
    from argos.hardware.audio import AudioPlayer
    from argos.hardware.lcd import St7789TextDisplay
    from argos.services.tts.cache import TTSCacheManager
    from argos.services.tts.filter import TtsFilterClient
    from argos.services.tts.kokoro import KokoroClient
    from argos.services.tts.voicevox import VoicevoxClient

log = logging.getLogger(__name__)

# 1文を読み終えて、次の文がこの秒数来なければ「考え中」に戻す。文の間の短い切れ目で表示がちらつかないようにする。
SPEAKING_GAP_SECONDS = 0.5


class SpeechController:
    """TTS合成・再生と、その中断制御・ミュート・LCD表示を担う。"""

    def __init__(
        self,
        *,
        settings: Settings,
        audio: AudioPlayer,
        lcd: St7789TextDisplay | None,
        tts_filter: TtsFilterClient,
        voicevox: VoicevoxClient,
        kokoro: KokoroClient,
        tts_cache: TTSCacheManager,
        dashboard_state: DashboardState,
        status: StatusController,
        voicevox_speakers_by_slot_key: dict[str, int],
        current_slot_key: Callable[[], str],
        is_current_slot: Callable[[str], bool],
        report_error: Callable[[str, Exception], None],
        shutdown: threading.Event,
        muted: bool = False,
    ) -> None:
        """依存する各サービスクライアントとコールバックを保持する。"""
        self._settings = settings
        self._audio = audio
        self._lcd = lcd
        self._tts_filter = tts_filter
        self._voicevox = voicevox
        self._kokoro = kokoro
        self._tts_cache = tts_cache
        self._dashboard_state = dashboard_state
        self._status = status
        self._voicevox_speakers_by_slot_key = voicevox_speakers_by_slot_key
        self._current_slot_key = current_slot_key
        self._is_current_slot = is_current_slot
        self._report_error = report_error
        self._shutdown = shutdown
        self._mute_lock = threading.Lock()
        self._muted = muted
        self._last_tts_finished_at = 0.0
        # 応答・状態案内を読み上げている間の数。画面の状態表示は別のスロットの処理で
        # 書き換わることがあるため、「ARGOSが話している最中か」は、これで判断する。
        self._activity_count = 0
        self._activity_lock = threading.Lock()
        # バージイン抑止用: 自分がウェイクワードを含むチャンクを読み上げている最中か。
        self._speaking_wakeword = False
        self._wakeword_aliases = tuple(alias.lower() for alias in settings.wakeword.aliases if alias)

    def is_muted(self) -> bool:
        """読み上げミュート中ならTrueを返す。"""
        with self._mute_lock:
            return self._muted

    def set_muted(self, muted: bool) -> bool:
        """ミュート状態を更新し、変化したかを返す。ミュート時は再生中の音声を止める。"""
        with self._mute_lock:
            changed = self._muted != muted
            self._muted = muted
        if muted:
            self._audio.cancel()
        return changed

    def is_speaking_wakeword(self) -> bool:
        """今まさに読み上げているチャンクがウェイクワードを含むか返す。

        バージイン運用でARGOS自身が「アルゴス」等と発話している最中は、
        AECで消し切れない残響が自己検知を起こしうるため割り込みを抑止する。
        """
        return self._speaking_wakeword

    def _chunk_contains_wakeword(self, text: str) -> bool:
        """読み上げテキストにウェイクワード別名が含まれるか判定する。"""
        lowered = text.lower()
        return any(alias in lowered for alias in self._wakeword_aliases)

    def is_tts_cooldown_active(self) -> bool:
        """TTS終了直後の自己音声対策クールダウン中か返す。"""
        cooldown = max(0.0, self._settings.wakeword.tts_cooldown_seconds)
        if cooldown <= 0:
            return False
        return time.monotonic() - self._last_tts_finished_at < cooldown

    @contextlib.contextmanager
    def _speaking_activity(self) -> Iterator[None]:
        """応答や状態案内を読み上げている間、話している最中として数える。"""
        with self._activity_lock:
            self._activity_count += 1
        try:
            yield
        finally:
            with self._activity_lock:
                self._activity_count -= 1

    def is_active(self) -> bool:
        """応答や状態案内を、読み上げている最中ならTrueを返す（合成待ちの間も含む）。"""
        with self._activity_lock:
            return self._activity_count > 0

    def synthesize_for_notice(self, text: str, speaker: int) -> bytes:
        """通知の読み上げ用に音声を作る。失敗してもエラー通知は出さない（循環を防ぐ）。"""
        return self._synthesize_tts(text, report_errors=False, speaker=speaker)

    def play_notice_audio(self, wav_data: bytes, text: str = "") -> bool:
        """通知の音声（読み上げ・警告音）を再生し、最後まで再生できたらTrueを返す。

        ARGOS自身の声をマイクが拾って反応しないよう、応答の読み上げと同じ対策を行う
        （ウェイクワードを含む文の間は割り込みを抑止し、終了後は一定時間、反応を抑える）。
        再生中に利用者の発話などで中断されたときは、Falseを返す。
        """
        self._wake_dashboard_display()
        self._speaking_wakeword = self._chunk_contains_wakeword(text)
        try:
            return self._audio.play_wav(wav_data) is not False
        finally:
            self._speaking_wakeword = False
            self._mark_tts_finished()

    def current_speaker_id(self) -> int:
        """現在のスロットのVOICEVOX話者IDを返す。"""
        return self._voicevox_speaker_for_slot("")

    def known_speaker_ids(self) -> set[int]:
        """スロットごとの話者IDと、既定の話者IDをまとめて返す。"""
        return {*self._voicevox_speakers_by_slot_key.values(), self._settings.voicevox.speaker}

    def speak_status(self, text: str, should_cancel: Callable[[], bool] | None = None) -> None:
        """短い状態メッセージを読み上げる。読み上げている間は、話している最中として数える。"""
        with self._speaking_activity():
            self._speak_status(text, should_cancel)

    def _speak_status(self, text: str, should_cancel: Callable[[], bool] | None = None) -> None:
        """短い状態メッセージを読み上げる（数え上げの内側の処理）。"""
        if should_cancel is not None and should_cancel():
            return
        log.info("状態通知: %s", text)
        self._show_lcd(text)
        if self.is_muted():
            return
        if self._settings.dry_run:
            print(f"ARGOS> {text}")
            return
        try:
            normalized = self._tts_filter.normalize(text)
        except Exception as exc:
            log.exception("状態通知のTTSフィルターに失敗しました")
            self._report_error("TTSフィルター", exc)
            return
        try:
            wav_data = self._synthesize_tts(normalized)
        except Exception:
            log.exception("状態通知のTTSに失敗しました")
            return
        if self.is_muted() or (should_cancel is not None and should_cancel()):
            return
        try:
            self._wake_dashboard_display()
            self._audio.play_wav(wav_data)
        except Exception as exc:
            log.exception("状態通知の音声再生に失敗しました")
            self._report_error("音声再生", exc)

    def speak_response_stream(self, deltas: Iterable[str], dashboard_message_id: str = "", slot_key: str = "") -> str:
        """応答差分を句読点で分割し、TTS へ順次投入する。読み上げている間は、話している最中として数える。"""
        with self._speaking_activity():
            return self._speak_response_stream(deltas, dashboard_message_id, slot_key)

    def _speak_response_stream(self, deltas: Iterable[str], dashboard_message_id: str = "", slot_key: str = "") -> str:
        """応答差分を句読点で分割し、TTS へ順次投入する（数え上げの内側の処理）。"""
        full_response = ""
        chunker = TextChunker(self._settings.tts.delimiters)
        if self._settings.dry_run:
            if not self.is_muted():
                print("ARGOS> ", end="", flush=True)
            for delta in deltas:
                full_response += delta
                if dashboard_message_id:
                    self._dashboard_state.append_message(dashboard_message_id, delta)
                if not self.is_muted():
                    print(delta, end="", flush=True)
            if not self.is_muted():
                print()
            return full_response

        stream_generation = self._current_generation()
        # 図・表・コードなど、画面にだけ出すものを読み上げから外す。
        speech_filter = SpeechStreamFilter()
        tts_queue: queue.Queue[str | None] = queue.Queue()
        worker = threading.Thread(target=self._tts_worker, args=(tts_queue, stream_generation, slot_key), daemon=True)
        worker.start()

        for delta in deltas:
            full_response += delta
            if dashboard_message_id:
                self._dashboard_state.append_message(dashboard_message_id, delta)
            log.info("エージェント応答差分: %s", delta[:120])
            for chunk in chunker.push(speech_filter.push(delta)):
                if self._current_generation() != stream_generation:
                    log.info("キャンセル済みのため TTS チャンクを読み上げません: %s", chunk[:80])
                    continue
                if slot_key and not self._is_current_slot(slot_key):
                    log.info("非表示スロットのため TTS チャンクを読み上げません: %s", chunk[:80])
                    continue
                log.info("TTS チャンク投入: %s", chunk[:80])
                tts_queue.put(chunk)

        final_chunks = chunker.push(speech_filter.finish())
        rest = chunker.flush()
        if rest:
            final_chunks.append(rest)
        for chunk in final_chunks:
            if self._current_generation() == stream_generation and (not slot_key or self._is_current_slot(slot_key)):
                log.info("TTS 最終チャンク投入: %s", chunk[:80])
                tts_queue.put(chunk)
        tts_queue.put(None)
        worker.join(timeout=300)
        return full_response

    def synthesize_response_stream(
        self, deltas: Iterable[str], slot_key: str = ""
    ) -> Iterable[tuple[str, str | bytes]]:
        """応答差分をテキストと文単位の合成WAVへ変換して順に生成する。

        PiZero端末などの遠隔ヘッド向けに、母艦のスピーカーでは再生せず、
        応答テキストの差分と、句読点で分割した文ごとのTTS合成WAVを返す。
        ローカル再生・ミュート・キャンセル世代・LCD表示には触れないため、
        目の前の端末での読み上げ制御とは独立して動く。

        Yields:
            ("text", delta): エージェント応答の差分テキスト。
            ("audio", wav_bytes): 文単位で合成したWAVバイト列。
        """
        chunker = TextChunker(self._settings.tts.delimiters)
        speech_filter = SpeechStreamFilter()
        for delta in deltas:
            if delta:
                yield ("text", delta)
            if self._settings.dry_run:
                continue
            for chunk in chunker.push(speech_filter.push(delta)):
                wav_data = self._synthesize_chunk(chunk, slot_key)
                if wav_data is not None:
                    yield ("audio", wav_data)
        if self._settings.dry_run:
            return
        final_chunks = chunker.push(speech_filter.finish())
        rest = chunker.flush()
        if rest:
            final_chunks.append(rest)
        for chunk in final_chunks:
            wav_data = self._synthesize_chunk(chunk, slot_key)
            if wav_data is not None:
                yield ("audio", wav_data)

    def synthesize_status_audio(self, text: str, slot_key: str = "") -> bytes | None:
        """ブラウザ配信用の短い状態案内を応答音声と同じ設定で合成する。"""
        return self._synthesize_chunk(text, slot_key)

    def _synthesize_chunk(self, chunk: str, slot_key: str = "") -> bytes | None:
        """1チャンクを正規化して合成し、失敗時はNoneを返す（ターンは継続する）。"""
        speech_text = text_for_speech(chunk)
        if not speech_text.strip():
            return None
        try:
            normalized = self._tts_filter.normalize(speech_text)
        except Exception as exc:
            log.exception("端末ターンのTTSフィルターに失敗しました")
            self._report_error("TTSフィルター", exc)
            return None
        if not normalized.strip():
            return None
        try:
            return self._synthesize_tts(normalized, slot_key)
        except Exception:
            log.exception("端末ターンのTTSに失敗しました")
            return None

    def _next_tts_chunk(self, tts_queue: queue.Queue[str | None], generation: int) -> str | None:
        """次の文を待つ。しばらく来なければ、エージェントがまだ考えているとして「考え中」に戻す。"""
        try:
            return tts_queue.get(timeout=SPEAKING_GAP_SECONDS)
        except queue.Empty:
            self._status.set(generation, "thinking")
            return tts_queue.get()

    def _tts_worker(self, tts_queue: queue.Queue[str | None], generation: int, slot_key: str = "") -> None:
        """TTS チャンクを順に合成して再生する。"""
        while True:
            chunk = self._next_tts_chunk(tts_queue, generation)
            if chunk is None:
                return
            if self._current_generation() != generation:
                self._drain_tts_queue(tts_queue)
                return
            if slot_key and not self._is_current_slot(slot_key):
                self._drain_tts_queue(tts_queue)
                return
            if self._should_stop_speaking(generation):
                self._drain_tts_queue(tts_queue)
                return
            self._show_lcd(chunk)
            self._status.set(generation, "speaking")
            try:
                normalized = self._tts_filter.normalize(chunk)
            except Exception as exc:
                log.exception("TTSフィルターに失敗しました")
                self._report_error("TTSフィルター", exc)
                self._drain_tts_queue(tts_queue)
                return
            if self._current_generation() != generation:
                self._drain_tts_queue(tts_queue)
                return
            try:
                wav_data = self._synthesize_tts(normalized, slot_key)
            except Exception:
                log.exception("TTSに失敗しました")
                self._drain_tts_queue(tts_queue)
                return
            if self._current_generation() != generation:
                self._drain_tts_queue(tts_queue)
                return
            if self._should_stop_speaking(generation):
                self._drain_tts_queue(tts_queue)
                return
            try:
                self._wake_dashboard_display()
                self._speaking_wakeword = self._chunk_contains_wakeword(normalized)
                self._audio.play_wav(wav_data)
                self._mark_tts_finished()
            except Exception as exc:
                log.exception("音声再生に失敗しました")
                self._report_error("音声再生", exc)
                self._drain_tts_queue(tts_queue)
                return
            finally:
                self._speaking_wakeword = False
            if self._current_generation() != generation:
                self._drain_tts_queue(tts_queue)
                return

    def _drain_tts_queue(self, tts_queue: queue.Queue[str | None]) -> None:
        """キャンセル済みの TTS キューに残ったチャンクを破棄する。"""
        while True:
            try:
                tts_queue.get_nowait()
            except queue.Empty:
                return

    def _synthesize_tts(self, text: str, slot_key: str = "", *, report_errors: bool = True, speaker: int | None = None) -> bytes:
        """VOICEVOXを優先し、未設定または失敗時はKokoroで音声を生成する。

        Kokoroが未導入なら、試さずに飛ばし、使えない理由を1つのエラーにまとめる。
        report_errors=Falseは、エラー通知の読み上げ自身が使うとき用で、失敗を通知にしない
        （通知が通知を呼ぶ循環を防ぐ）。speakerを指定すると、その話者IDで生成する。
        """
        speaker_id = self._voicevox_speaker_for_slot(slot_key) if speaker is None else speaker
        if self._settings.tts.cache_enabled:
            cached = self._tts_cache.get(text, speaker_id)
            if cached is not None:
                return cached

        voicevox_error: Exception | None = None
        if self._settings.voicevox.url.strip():
            try:
                wav_data = self._voicevox.synthesize(text, speaker=speaker_id)
                if self._settings.tts.cache_enabled:
                    self._tts_cache.set(text, speaker_id, wav_data)
                return wav_data
            except Exception as exc:
                voicevox_error = exc
                if getattr(self._kokoro, "available", True):
                    log.exception("VOICEVOXに失敗しました。Kokoroへフォールバックします")
                    if report_errors:
                        self._report_error("VOICEVOX", exc)
                else:
                    log.exception("VOICEVOXに失敗しました。Kokoroも未導入のため、音声を作れません")
        if not getattr(self._kokoro, "available", True):
            reason = f"VOICEVOXに失敗しました({voicevox_error})" if voicevox_error else "VOICEVOXが未設定です"
            error = RuntimeError(f"{reason}。ローカルのKokoroも未導入のため、音声を作れません。")
            if report_errors:
                self._report_error("音声合成", error)
            raise error
        try:
            wav_data = self._kokoro.synthesize(text)
            if self._settings.tts.cache_enabled:
                self._tts_cache.set(text, speaker_id, wav_data)
            return wav_data
        except Exception as exc:
            log.exception("Kokoroに失敗しました")
            if report_errors:
                self._report_error("音声合成", exc)
            raise

    def _voicevox_speaker_for_slot(self, slot_key: str = "") -> int:
        """指定スロットまたは現在スロットのVOICEVOX話者IDを返す。"""
        key = slot_key or self._current_slot_key()
        return self._voicevox_speakers_by_slot_key.get(key, self._settings.voicevox.speaker)

    def _should_stop_speaking(self, generation: int) -> bool:
        """読み上げをやめるべきかを返す。

        ミュート中は解除を待たずにやめる。待つと応答が終わらず、状態が「考え中」のまま残るため。
        """
        return self.is_muted() or self._current_generation() != generation or self._shutdown.is_set()

    def _wake_dashboard_display(self) -> None:
        """読み上げ開始に合わせてダッシュボードのスクリーンセーバーを解除する。"""
        self._dashboard_state.wake_display()

    def _mark_tts_finished(self) -> None:
        """ウェイクワード自己検知を避けるためTTS終了時刻を記録する。"""
        self._last_tts_finished_at = time.monotonic()

    def _show_lcd(self, text: str) -> None:
        """LCDが有効ならテキストを表示する。"""
        if self._lcd is None:
            return
        try:
            self._lcd.show_text(text)
        except Exception:
            log.exception("LCD表示に失敗しました")

    def _current_generation(self) -> int:
        """現在の対話世代トークンを返す。"""
        return self._status.current_generation()
