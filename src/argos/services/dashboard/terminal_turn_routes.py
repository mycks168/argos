"""端末からの1ターン（POST /api/terminal/turn）の受け口と、端末へのイベントの書き出し。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from http import HTTPStatus

from argos.services.audio.opus_codec import OpusCodecError, decode_audio_to_wav
from argos.services.dashboard.request_base import DashboardRequestBase
from argos.services.dashboard.terminal_events import (
    accepts_text_only,
    encode_audio_event_to_opus,
    is_voice_event,
)
from argos.services.dashboard.terminal_gateway import TerminalGateway
from argos.services.dashboard.terminal_stream_endpoint import (
    TurnEvent,
    is_valid_turn_id,
)

log = logging.getLogger(__name__)

# 通知ストリーム（/api/terminal/notices）を受け取れる端末が、音声の操作に付けるヘッダー。
NOTICE_LISTENER_HEADER = "X-Argos-Notice-Listener"
# 「アルゴス」と呼ばれて始まった発話に、端末が付けるヘッダー。PTT の発話には付けない。
WAKEWORD_HEADER = "X-Argos-Wakeword"
# 送り直した呼びかけの発話を、いつ話し始め・話し終えたか（要求を送った時点から何ミリ秒前か）。
STARTED_MS_AGO_HEADER = "X-Argos-Started-Ms-Ago"
ENDED_MS_AGO_HEADER = "X-Argos-Ended-Ms-Ago"
# prompt=発話（スロットを指定すれば、そのエージェントに頼む）、assist=スロットを指定していても ARGOS への話しかけとして扱う発話、
# relay=チャットなどから届いた相談（スロットの指定が必要）、observe=端末に送信済みの入力の観測、background=子の回答の取得
SPOKEN_INPUT_MODES = frozenset({"prompt", "assist"})
INPUT_MODES = SPOKEN_INPUT_MODES | {"relay", "observe", "background"}
BROWSER_AUDIO_TYPES = frozenset({"audio/ogg", "audio/opus", "audio/mp4", "video/mp4", "audio/webm"})
WAV_TYPES = frozenset({"", "audio/wav", "audio/x-wav"})


@dataclass(frozen=True)
class TurnInput:
    """端末から届いた入力。音声なら wav_bytes、文字なら text が入る。"""

    wav_bytes: bytes | None = None
    text: str | None = None


class InputError(ValueError):
    """端末の入力を受け取れない理由と、返す HTTP の状態。"""

    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        """理由と状態を持つ。"""
        super().__init__(message)
        self.status = status


def decode_turn_input(content_type: str, body: bytes) -> TurnInput:
    """Content-Type に応じて、本文を文字か WAV の入力にする。

    - ``text/plain``: テキストをそのままエージェントへ（STTスキップ）
    - ``audio/ogg`` / ``audio/opus`` / ``audio/mp4`` / ``audio/webm``: ブラウザや端末の録音（WAVへデコード）
    - ``audio/wav``（既定）: 録音WAV
    """
    if content_type == "text/plain":
        try:
            return TurnInput(text=body.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise InputError("テキストのデコードに失敗しました") from exc
    if content_type in BROWSER_AUDIO_TYPES:
        try:
            return TurnInput(wav_bytes=decode_audio_to_wav(body))
        except OpusCodecError as exc:
            log.warning("端末ターンのブラウザ音声デコードに失敗しました: %s", exc)
            raise InputError("音声デコードに失敗しました") from exc
    if content_type in WAV_TYPES:
        return TurnInput(wav_bytes=body)
    raise InputError("対応していない入力形式です", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)


class TerminalTurnRoutes(DashboardRequestBase):
    """端末からの1ターンを受け、エージェントの応答（と音声）を SSE で返す。"""

    def _receive_terminal_turn(self) -> None:
        """端末ターンを受け取り、STT/直接テキスト→エージェント→(TTS)結果をSSEで返す。

        出力に音声を含めるかは Accept ヘッダで決める。``text/plain`` のみなら音声を返さない
        （母艦も端末も読み上げない）。それ以外は音声も返し、コーデックは ``X-Argos-Audio`` に従う。
        """
        target = self._turn_target()
        if target is None:
            return
        terminal, slot = target
        turn_input = self._accepted_input(terminal)
        if turn_input is None:
            return
        want_audio = self._wants_turn_audio()
        self._start_event_stream(is_finite=True)
        self._write_terminal_events(lambda: self._turn_events(terminal, turn_input, want_audio, slot), want_audio, "端末ターン処理")

    def _turn_target(self) -> tuple[TerminalGateway, tuple[str, str]] | None:
        """認証と端末 API の口を確かめ、宛先のスロット（名前と provider。どちらも空なら今のスロット）を返す。"""
        if not self._require_token():
            return None
        terminal = self._terminal()
        if terminal is None:
            return None
        slot = (self._query("name").strip(), self._query("provider").strip())
        if bool(slot[0]) != bool(slot[1]):
            self._send_json({"error": "スロット名とproviderは両方指定してください"}, HTTPStatus.BAD_REQUEST)
            return None
        if not self._is_wakeword_call():
            self._note_notice_listener(terminal)
        return terminal, slot

    def _accepted_input(self, terminal: TerminalGateway) -> TurnInput | None:
        """入力を読み、入力方式と発話 ID を確かめる。受け取れなければ応答を返して None。"""
        try:
            turn_input = self._read_turn_input()
        except InputError as exc:
            self._send_json({"error": str(exc)}, exc.status)
            return None
        if not self._is_valid_input_mode(turn_input) or self._yields_to_mothership(terminal):
            return None
        if not self._claims_new_turn(terminal):
            return None
        return turn_input

    def _read_turn_input(self) -> TurnInput:
        """本文を読み、入力の形にする。"""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise InputError("Content-Length が不正です") from exc
        if length <= 0 or length > self.context.config.uploads.max_bytes:
            raise InputError("入力サイズが不正です")
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        return decode_turn_input(content_type, self.rfile.read(length))

    def _is_valid_input_mode(self, turn_input: TurnInput) -> bool:
        """入力方式を確かめる。観測と子の回答の取得は文字の入力だけで受ける。"""
        input_mode = self._query("input_mode", "prompt")
        needs_text = input_mode not in SPOKEN_INPUT_MODES
        lacks_slot = input_mode == "relay" and not self._query("name").strip()
        if input_mode not in INPUT_MODES or (needs_text and turn_input.text is None) or lacks_slot:
            self._send_json({"error": "入力方式が不正です"}, HTTPStatus.BAD_REQUEST)
            return False
        return True

    def _yields_to_mothership(self, terminal: TerminalGateway) -> bool:
        """呼びかけの発話に母艦が答えるなら、409 を返してTrueを返す。端末が答えるなら、声の出力先を端末へ向ける。"""
        if not self._is_wakeword_call():
            return False
        started_seconds_ago = self._seconds_ago(STARTED_MS_AGO_HEADER)
        ended_seconds_ago = self._seconds_ago(ENDED_MS_AGO_HEADER)
        # 話した時刻が分からなければ、別の呼びかけを捨てないよう、端末に答えさせる。
        if started_seconds_ago is None or ended_seconds_ago is None:
            is_superseded = False
        else:
            is_superseded = terminal.is_resent_call_superseded(started_seconds_ago, ended_seconds_ago)
        if is_superseded:
            self._send_json({"error": "ARGOS 本体が答えます"}, HTTPStatus.CONFLICT)
            return True
        self._note_notice_listener(terminal)
        return False

    def _seconds_ago(self, header: str) -> float | None:
        """何ミリ秒前かを書いたヘッダーを秒で返す。無い・数字でないなら None。"""
        value = self._header(header)
        return int(value) / 1000 if value.isdecimal() else None

    def _claims_new_turn(self, terminal: TerminalGateway) -> bool:
        """送り直しの発話 ID が受け取り済みなら 409 を返して False を返す。ID が無ければ True。"""
        turn_id = self._header("X-Argos-Turn-Id")
        if not turn_id:
            return True
        if not is_valid_turn_id(turn_id):
            self._send_json({"error": "X-Argos-Turn-Id が不正です"}, HTTPStatus.BAD_REQUEST)
            return False
        if not terminal.claim_turn_id(turn_id):
            self._send_json({"error": "この発話は受け取り済みです"}, HTTPStatus.CONFLICT)
            return False
        return True

    def _text_only_events(self, terminal: TerminalGateway, text: str, want_audio: bool, slot: tuple[str, str]) -> Iterator[TurnEvent]:
        """文字だけで受ける入力方式（relay・observe・background）のイベントを作る。"""
        mode = self._query("input_mode")
        if mode == "relay":
            return terminal.relay_turn(text, *slot)
        collect = terminal.observe_turn if mode == "observe" else terminal.background_turn
        return collect(text, want_audio, *slot)

    def _turn_events(self, terminal: TerminalGateway, turn_input: TurnInput, want_audio: bool, slot: tuple[str, str]) -> Iterator[TurnEvent]:
        """入力方式に応じて、端末へ返すイベントを作る。端末へ送信済みの入力はエージェントへ二度送らない。"""
        mode = self._query("input_mode", "prompt")
        if mode not in SPOKEN_INPUT_MODES:
            return self._text_only_events(terminal, turn_input.text or "", want_audio, slot)
        if self._is_wakeword_call():
            return terminal.process_called_turn(turn_input.wav_bytes, turn_input.text, want_audio, slot)
        if mode == "assist":
            return terminal.process_assist_turn(turn_input.wav_bytes, turn_input.text, want_audio, slot)
        # スロットを省いた要求は、どちらも空文字で届くので、今のスロットで答える。
        slot_name, slot_provider = slot
        return terminal.process_turn(
            turn_input.wav_bytes, text=turn_input.text, want_audio=want_audio, slot_name=slot_name, slot_provider=slot_provider
        )

    def _note_notice_listener(self, terminal: TerminalGateway) -> None:
        """通知を受け取れる端末（X-Argos-Notice-Listener）からの音声の操作なら、ARGOSから鳴らす音を端末へ向ける。"""
        if self._header(NOTICE_LISTENER_HEADER) == "1":
            terminal.use_terminal_speech()

    def _is_wakeword_call(self) -> bool:
        """「アルゴス」と呼ばれて始まった発話かを返す。"""
        return self._header(WAKEWORD_HEADER) == "1"

    def _wants_turn_audio(self) -> bool:
        """応答に声を付けるかを決める。text だけを求めた端末と、ミュート中のアプリには付けない。"""
        return not accepts_text_only(self.headers.get("Accept", "")) and not self._is_muted_listener()

    def _is_muted_listener(self) -> bool:
        """ミュート中に、通知を受け取れる端末（スマホのアプリ）からの要求かを返す。

        アプリは自分で声を鳴らすため、ダッシュボードのミュートを要求ごとに確かめて、声を作らない・送らない。
        """
        return self._header(NOTICE_LISTENER_HEADER) == "1" and self.context.state.is_audio_muted()

    def _drops_muted_voice(self, event: TurnEvent) -> bool:
        """ミュート中のアプリへは、声のイベントを送らないと判定する。"""
        return is_voice_event(event) and self._is_muted_listener()

    def _write_terminal_events(self, events: Callable[[], Iterable[TurnEvent]], want_audio: bool, purpose: str) -> None:
        """端末向けのイベントを順にSSEで書き出す。途中の失敗はerrorイベントで知らせる。

        イベントを作る処理（エージェント呼び出し・音声合成）も、応答ヘッダを送った後に動くため、
        その失敗もここで受けてerrorイベントにする。
        """
        # X-Argos-Audio: opus のとき、応答音声チャンクをOpusへ変換して返す。
        wants_opus = want_audio and self._header("X-Argos-Audio").lower() == "opus"
        try:
            for event in events():
                if self._drops_muted_voice(event):
                    # 応答の途中でミュートしたときは、そこから先の声を送らない。
                    continue
                self._write_event(str(event.get("event", "message")), encode_audio_event_to_opus(event) if wants_opus else event)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            log.exception("%sでエラーが発生しました", purpose)
            try:
                self._write_event("error", {"event": "error", "message": "内部エラー"})
            except (BrokenPipeError, ConnectionResetError):
                return
