"""VOICEVOX クライアント。"""

from __future__ import annotations

from dataclasses import dataclass

import requests

from argos.services.audio.opus_codec import decode_opus_to_wav


@dataclass(frozen=True)
class VoicevoxVoice:
    """既定の話者と、声の出し方（出力のサンプリング周波数・話す速さ・音量）。"""

    speaker: int
    sample_rate: int
    speed_scale: float
    volume_scale: float = 1.0


class VoicevoxClient:
    """VOICEVOX Engine でテキストから WAV を生成する。"""

    def __init__(
        self,
        base_url: str,
        voice: VoicevoxVoice,
        bearer_token: str = "",
        accept_opus: bool = False,
    ) -> None:
        """API のベース URL、話者と声の出し方、Bearerトークン、Opus 受信設定を保持する。"""
        self._base_url = base_url.rstrip("/")
        self._speaker = voice.speaker
        self._sample_rate = voice.sample_rate
        self._speed_scale = voice.speed_scale
        self._volume_scale = voice.volume_scale
        self._bearer_token = bearer_token
        self._accept_opus = accept_opus

    def _headers(self, *, json_content: bool = False) -> dict[str, str]:
        """VOICEVOXへ送るHTTPヘッダーを組み立てる。"""
        headers = {"Content-Type": "application/json"} if json_content else {}
        if self._bearer_token:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        return headers

    def synthesize(self, text: str, speaker: int | None = None) -> bytes:
        """VOICEVOX の audio_query と synthesis を呼び出して WAV を返す。

        Opus 受信が有効な場合は synthesis に Accept: audio/opus を付与し、
        ラッパーが Ogg Opus を返したら WAV にデコードして返す。
        """
        speaker_id = self._speaker if speaker is None else speaker
        query: dict[str, str | int] = {"text": text, "speaker": speaker_id}
        query_response = requests.post(
            f"{self._base_url}/audio_query",
            params=query,
            headers=self._headers(),
            timeout=10,
        )
        if query_response.status_code != 200:
            raise RuntimeError(f"VOICEVOX audio_query エラー {query_response.status_code}: {query_response.text[:200]}")
        query = query_response.json()
        query["outputSamplingRate"] = self._sample_rate
        query["speedScale"] = self._speed_scale
        query["volumeScale"] = self._volume_scale
        headers = self._headers(json_content=True)
        if self._accept_opus:
            headers["Accept"] = "audio/opus"
        synth_response = requests.post(
            f"{self._base_url}/synthesis",
            params={"speaker": speaker_id},
            json=query,
            headers=headers,
            timeout=60,
        )
        if synth_response.status_code != 200:
            raise RuntimeError(f"VOICEVOX synthesis エラー {synth_response.status_code}: {synth_response.text[:200]}")
        if synth_response.content[:4] == b"OggS":
            return decode_opus_to_wav(synth_response.content)
        return synth_response.content
