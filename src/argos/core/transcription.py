"""録音の文字起こし。stt-gateway を優先し、だめなら手元の faster-whisper を使う。"""

from __future__ import annotations

import logging
from collections.abc import Callable

from argos.config.settings import Settings
from argos.services.stt.gateway import SttGatewayClient
from argos.services.stt.stream import SttStreamUtterance
from argos.services.stt.whisper import FasterWhisperClient

log = logging.getLogger(__name__)


class Transcriber:
    """録音ファイルやストリーミングの発話を文字起こしする。"""

    def __init__(
        self,
        settings: Settings,
        gateway: SttGatewayClient,
        local: FasterWhisperClient,
        report_error: Callable[[str, Exception], None],
    ) -> None:
        """設定・stt-gateway・手元の Whisper と、エラーの知らせ先を受け取る。"""
        self._settings = settings
        self._gateway = gateway
        self._local = local
        self._report_error = report_error

    def transcribe_wav(self, wav_path: str) -> str:
        """stt-gatewayを優先し、未設定または失敗時はfaster-whisperで文字起こしする。

        faster-whisperが未導入なら、試さずに飛ばし、使えない理由をまとめたエラーにする
        （呼び出し元がエラー通知を出し、読み上げる）。
        """
        gateway_error: Exception | None = None
        if self._settings.stt.gateway_url.strip():
            try:
                return self._gateway.transcribe(wav_path)
            except Exception as exc:
                gateway_error = exc
                log.exception("stt-gatewayに失敗しました")
        if not self._local.available:
            reason = f"stt-gatewayに失敗しました({gateway_error})" if gateway_error else "stt-gatewayが未設定です"
            raise RuntimeError(f"{reason}。ローカルのfaster-whisperも未導入のため、音声を認識できません。") from gateway_error
        if gateway_error is not None:
            log.info("faster-whisperへフォールバックします")
            self._report_error("stt-gateway", gateway_error)
        return self._local.transcribe(wav_path)

    def transcribe_recording(self, wav_path: str, stream: SttStreamUtterance | None) -> str:
        """ストリーミングで送った発話があればその文字起こしを使い、だめならWAVで文字起こしする。"""
        if stream is not None:
            try:
                return stream.finish()
            except Exception as exc:
                log.warning("ストリーミング文字起こしに失敗したため、録音ファイルで文字起こしします: %s", exc)
                self._report_error("stt-gateway（ストリーミング）", exc)
        return self.transcribe_wav(wav_path)
