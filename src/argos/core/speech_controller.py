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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from argos.config.settings import Settings
from argos.core.speech_synthesis import SpeechSynthesizer
from argos.core.status_controller import StatusController
from argos.services.agent.response_text import SpeechStreamFilter, text_for_speech
from argos.services.dashboard.state import DashboardState
from argos.services.tts.chunker import TextChunker

if TYPE_CHECKING:
    from argos.hardware.audio import AudioPlayer
    from argos.hardware.lcd import St7789TextDisplay

log = logging.getLogger(__name__)

# 1文を読み終えて、次の文がこの秒数来なければ「考え中」に戻す。文の間の短い切れ目で表示がちらつかないようにする。
SPEAKING_GAP_SECONDS = 0.5
# 応答の読み上げが終わるのを待つ上限の秒数
RESPONSE_SPEECH_JOIN_SECONDS = 300


@dataclass(frozen=True)
class SpeechOutputs:
    """読み上げの出し先。音・LCD・ダッシュボード・状態表示と、エラーの知らせ先。"""

    audio: AudioPlayer
    lcd: St7789TextDisplay | None
    dashboard_state: DashboardState
    status: StatusController
    report_error: Callable[[str, Exception], None]


class SpeechController:
    """TTS合成・再生と、その中断制御・ミュート・LCD表示を担う。"""

    def __init__(
        self,
        settings: Settings,
        synthesizer: SpeechSynthesizer,
        outputs: SpeechOutputs,
        is_current_slot: Callable[[str], bool],
        shutdown: threading.Event,
    ) -> None:
        """設定・音声の作り手・出し先と、読み上げを止める条件を保持する。ミュートは set_muted で変える。"""
        self._settings = settings
        self._synthesizer = synthesizer
        self._audio = outputs.audio
        self._lcd = outputs.lcd
        self._dashboard_state = outputs.dashboard_state
        self._status = outputs.status
        self._report_error = outputs.report_error
        self._is_current_slot = is_current_slot
        self._shutdown = shutdown
        self._mute_lock = threading.Lock()
        self._muted = False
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
        return self._synthesizer.synthesize(text, report_errors=False, speaker=speaker)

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
        return self._synthesizer.voices.speaker_for()

    def known_speaker_ids(self) -> set[int]:
        """スロットごとの話者IDと、既定の話者IDをまとめて返す。"""
        return self._synthesizer.voices.known_speaker_ids()

    def speak_status(
        self,
        text: str,
        should_cancel: Callable[[], bool] | None = None,
        send_elsewhere: Callable[[bytes, str], bool] | None = None,
    ) -> None:
        """短い状態メッセージを読み上げる。読み上げている間は、話している最中として数える。

        send_elsewhere は、音声をほかの端末へ送る処理。送れた（True）ときは、母艦では鳴らさない。
        """
        with self._speaking_activity():
            self._speak_status(text, should_cancel, send_elsewhere)

    def _speak_status(
        self,
        text: str,
        should_cancel: Callable[[], bool] | None = None,
        send_elsewhere: Callable[[bytes, str], bool] | None = None,
    ) -> None:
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
        wav_data = self._status_audio(text)
        if wav_data is None or self.is_muted() or (should_cancel is not None and should_cancel()):
            return
        try:
            if send_elsewhere is None or not send_elsewhere(wav_data, text):
                self._wake_dashboard_display()
                self._audio.play_wav(wav_data)
        except Exception as exc:
            log.exception("状態通知の音声再生に失敗しました")
            self._report_error("音声再生", exc)

    def _status_audio(self, text: str) -> bytes | None:
        """状態案内の文を整えて音声にする。失敗したら記録して None を返す。"""
        try:
            normalized = self._synthesizer.normalize(text)
        except Exception as exc:
            log.exception("状態通知のTTSフィルターに失敗しました")
            self._report_error("TTSフィルター", exc)
            return None
        try:
            return self._synthesizer.synthesize(normalized)
        except Exception:
            log.exception("状態通知のTTSに失敗しました")
            return None

    def speak_response_stream(self, deltas: Iterable[str], dashboard_message_id: str = "", slot_key: str = "") -> str:
        """応答差分を句読点で分割し、TTS へ順次投入する。読み上げている間は、話している最中として数える。"""
        with self._speaking_activity():
            return self._speak_response_stream(deltas, dashboard_message_id, slot_key)

    def _speak_response_stream(self, deltas: Iterable[str], dashboard_message_id: str = "", slot_key: str = "") -> str:
        """応答差分を句読点で分割し、TTS へ順次投入する（数え上げの内側の処理）。"""
        if self._settings.dry_run:
            return self._print_response(deltas, dashboard_message_id)
        stream_generation = self._current_generation()
        chunker = TextChunker(self._settings.tts.delimiters)
        # 図・表・コードなど、画面にだけ出すものを読み上げから外す。
        speech_filter = SpeechStreamFilter()
        tts_queue: queue.Queue[str | None] = queue.Queue()
        worker = threading.Thread(target=self._tts_worker, args=(tts_queue, stream_generation, slot_key), daemon=True)
        worker.start()
        full_response = ""
        for delta in deltas:
            full_response += delta
            self._append_dashboard_message(dashboard_message_id, delta)
            log.info("エージェント応答差分: %s", delta[:120])
            for chunk in chunker.push(speech_filter.push(delta)):
                self._enqueue_chunk(tts_queue, chunk, stream_generation, slot_key)
        for chunk in _final_chunks(chunker, speech_filter):
            if self._can_speak_chunk(stream_generation, slot_key):
                log.info("TTS 最終チャンク投入: %s", chunk[:80])
                tts_queue.put(chunk)
        tts_queue.put(None)
        worker.join(timeout=RESPONSE_SPEECH_JOIN_SECONDS)
        return full_response

    def _print_response(self, deltas: Iterable[str], dashboard_message_id: str) -> str:
        """dry_run のとき、応答を読み上げずに画面へ出す。"""
        full_response = ""
        if not self.is_muted():
            print("ARGOS> ", end="", flush=True)
        for delta in deltas:
            full_response += delta
            self._append_dashboard_message(dashboard_message_id, delta)
            if not self.is_muted():
                print(delta, end="", flush=True)
        if not self.is_muted():
            print()
        return full_response

    def _append_dashboard_message(self, dashboard_message_id: str, delta: str) -> None:
        """ダッシュボードの会話に応答の続きを足す。会話の ID がなければ何もしない。"""
        if dashboard_message_id:
            self._dashboard_state.append_message(dashboard_message_id, delta)

    def _can_speak_chunk(self, generation: int, slot_key: str) -> bool:
        """取り消されておらず、表示中のスロットの応答なら、読み上げてよい。"""
        return self._current_generation() == generation and (not slot_key or self._is_current_slot(slot_key))

    def _enqueue_chunk(self, tts_queue: queue.Queue[str | None], chunk: str, generation: int, slot_key: str) -> None:
        """読み上げてよい文だけを、読み上げの順番待ちに入れる。読み上げない理由は記録する。"""
        if self._current_generation() != generation:
            log.info("キャンセル済みのため TTS チャンクを読み上げません: %s", chunk[:80])
            return
        if slot_key and not self._is_current_slot(slot_key):
            log.info("非表示スロットのため TTS チャンクを読み上げません: %s", chunk[:80])
            return
        log.info("TTS チャンク投入: %s", chunk[:80])
        tts_queue.put(chunk)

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
        for chunk in _final_chunks(chunker, speech_filter):
            wav_data = self._synthesize_chunk(chunk, slot_key)
            if wav_data is not None:
                yield ("audio", wav_data)

    def synthesize_status_audio(self, text: str, slot_key: str = "") -> bytes | None:
        """ブラウザ配信用の短い状態案内を応答音声と同じ設定で合成する。"""
        return self._synthesize_chunk(text, slot_key)

    def _synthesize_chunk(self, chunk: str, slot_key: str = "") -> bytes | None:
        """1チャンクを正規化して合成し、失敗時はNoneを返す（ターンは継続する）。"""
        normalized = self._normalized_speech_text(chunk)
        if not normalized:
            return None
        try:
            return self._synthesizer.synthesize(normalized, slot_key)
        except Exception:
            log.exception("端末ターンのTTSに失敗しました")
            return None

    def _normalized_speech_text(self, chunk: str) -> str:
        """読み上げる部分だけを取り出して整える。読み上げるものがないか、失敗したら空文字を返す。"""
        speech_text = text_for_speech(chunk)
        if not speech_text.strip():
            return ""
        try:
            normalized = self._synthesizer.normalize(speech_text)
        except Exception as exc:
            log.exception("端末ターンのTTSフィルターに失敗しました")
            self._report_error("TTSフィルター", exc)
            return ""
        return normalized if normalized.strip() else ""

    def _next_tts_chunk(self, tts_queue: queue.Queue[str | None], generation: int) -> str | None:
        """次の文を待つ。しばらく来なければ、エージェントがまだ考えているとして「考え中」に戻す。"""
        try:
            return tts_queue.get(timeout=SPEAKING_GAP_SECONDS)
        except queue.Empty:
            self._status.set(generation, "thinking")
            return tts_queue.get()

    def _tts_worker(self, tts_queue: queue.Queue[str | None], generation: int, slot_key: str = "") -> None:
        """TTS チャンクを順に合成して再生する。止めるべきときは、残りを捨てて終える。"""
        while True:
            chunk = self._next_tts_chunk(tts_queue, generation)
            if chunk is None:
                return
            if not self._speak_chunk(chunk, generation, slot_key):
                self._drain_tts_queue(tts_queue)
                return

    def _speak_chunk(self, chunk: str, generation: int, slot_key: str) -> bool:
        """1文を合成して再生する。続けて読み上げてよければ True、やめるなら False を返す。"""
        if not self._can_speak_chunk(generation, slot_key) or self._should_stop_speaking(generation):
            return False
        self._show_lcd(chunk)
        self._status.set(generation, "speaking")
        speech = self._chunk_audio(chunk, generation, slot_key)
        if speech is None or self._should_stop_speaking(generation):
            return False
        normalized, wav_data = speech
        if not self._play_chunk(normalized, wav_data):
            return False
        return self._current_generation() == generation

    def _chunk_audio(self, chunk: str, generation: int, slot_key: str) -> tuple[str, bytes] | None:
        """1文を整えて音声にし、整えた文と音声を返す。失敗したか取り消されたら None を返す。"""
        try:
            normalized = self._synthesizer.normalize(chunk)
        except Exception as exc:
            log.exception("TTSフィルターに失敗しました")
            self._report_error("TTSフィルター", exc)
            return None
        if self._current_generation() != generation:
            return None
        try:
            wav_data = self._synthesizer.synthesize(normalized, slot_key)
        except Exception:
            log.exception("TTSに失敗しました")
            return None
        return normalized, wav_data

    def _play_chunk(self, normalized: str, wav_data: bytes) -> bool:
        """1文の音声を再生する。再生に失敗したら知らせて False を返す。"""
        try:
            self._wake_dashboard_display()
            self._speaking_wakeword = self._chunk_contains_wakeword(normalized)
            self._audio.play_wav(wav_data)
            self._mark_tts_finished()
        except Exception as exc:
            log.exception("音声再生に失敗しました")
            self._report_error("音声再生", exc)
            return False
        finally:
            self._speaking_wakeword = False
        return True

    def _drain_tts_queue(self, tts_queue: queue.Queue[str | None]) -> None:
        """キャンセル済みの TTS キューに残ったチャンクを破棄する。"""
        while True:
            try:
                tts_queue.get_nowait()
            except queue.Empty:
                return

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


def _final_chunks(chunker: TextChunker, speech_filter: SpeechStreamFilter) -> list[str]:
    """応答の終わりに、まだ区切れていない残りの文を取り出す。"""
    final_chunks = chunker.push(speech_filter.finish())
    rest = chunker.flush()
    if rest:
        final_chunks.append(rest)
    return final_chunks
