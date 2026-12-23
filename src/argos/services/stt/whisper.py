"""faster-whisper クライアント。"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Iterable
from typing import Protocol


class WhisperSegment(Protocol):
    """文字起こし結果の1区間。"""

    text: str


class WhisperModel(Protocol):
    """ARGOS が使う faster-whisper のモデルの操作。"""

    def transcribe(self, audio: str, *, language: str) -> tuple[Iterable[WhisperSegment], object]:
        """音声ファイルを文字起こしし、区間と付帯情報を返す。"""


class FasterWhisperClient:
    """faster-whisper でローカル文字起こしを行う。"""

    def __init__(self, model_size: str, language: str, device: str, compute_type: str) -> None:
        """モデルサイズ、言語、実行デバイス、計算型を保持する。"""
        self._model_size = model_size
        self._language = language
        self._device = device
        self._compute_type = compute_type
        self._model: WhisperModel | None = None

    @property
    def available(self) -> bool:
        """faster-whisper が導入済みで使えればTrueを返す。未導入なら、試さずに飛ばすための判定。"""
        return self._model is not None or importlib.util.find_spec("faster_whisper") is not None

    def transcribe(self, wav_path: str) -> str:
        """WAV ファイルを faster-whisper で文字起こしする。"""
        if not os.path.exists(wav_path):
            raise FileNotFoundError(f"WAV ファイルが見つかりません: {wav_path}")
        model = self._load_model()
        segments, _info = model.transcribe(wav_path, language=self._language)
        return "".join(segment.text for segment in segments).strip()

    def _load_model(self) -> WhisperModel:
        """初回利用時だけWhisperモデルを読み込む。"""
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel as FasterWhisperModel
        except ImportError as exc:
            raise RuntimeError("faster-whisper が未導入です。`uv sync --extra whisper` を実行してください。") from exc
        model: WhisperModel = FasterWhisperModel(
            self._model_size,
            device=self._device,
            compute_type=self._compute_type,
        )
        self._model = model
        return model
