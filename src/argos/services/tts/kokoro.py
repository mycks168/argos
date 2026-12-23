"""Kokoro TTS クライアント。"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterable
from io import BytesIO
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt


@runtime_checkable
class Tensor(Protocol):
    """Kokoro が返す音声のテンソル（torch.Tensor の一部）。"""

    def detach(self) -> Tensor:
        """計算の履歴から切り離したテンソルを返す。"""

    def cpu(self) -> Tensor:
        """CPU のメモリへ移したテンソルを返す。"""

    def numpy(self) -> npt.NDArray[np.float32]:
        """numpy の配列にして返す。"""


class KokoroResult(Protocol):
    """パイプラインが返す1区間の結果。"""

    audio: Tensor | npt.NDArray[np.float32]


class KokoroPipeline(Protocol):
    """ARGOS が使う Kokoro のパイプラインの操作。"""

    def __call__(self, text: str, *, voice: str, speed: float) -> Iterable[KokoroResult]:
        """テキストを区間ごとに音声へ変える。"""


class KokoroClient:
    """Kokoro でテキストから WAV を生成する。"""

    def __init__(self, voice: str, speed: float, repo_id: str, sample_rate: int) -> None:
        """話者、話速、モデルID、出力サンプリングレートを保持する。"""
        self._voice = voice
        self._speed = speed
        self._repo_id = repo_id
        self._sample_rate = sample_rate
        self._pipeline: KokoroPipeline | None = None

    @property
    def available(self) -> bool:
        """Kokoro が導入済みで使えればTrueを返す。未導入なら、試さずに飛ばすための判定。"""
        return self._pipeline is not None or importlib.util.find_spec("kokoro") is not None

    def synthesize(self, text: str) -> bytes:
        """Kokoro の日本語パイプラインで WAV を返す。"""
        pipeline = self._load_pipeline()
        audio_parts: list[npt.NDArray[np.float32]] = []
        for result in pipeline(text, voice=self._voice, speed=self._speed):
            audio = result.audio
            audio_parts.append(audio.detach().cpu().numpy() if isinstance(audio, Tensor) else audio)
        if not audio_parts:
            raise RuntimeError("Kokoro が音声を生成しませんでした")

        import numpy as np
        import soundfile as sf

        samples = np.concatenate(audio_parts) if len(audio_parts) > 1 else audio_parts[0]
        wav_buffer = BytesIO()
        sf.write(wav_buffer, samples, self._sample_rate, format="WAV", subtype="PCM_16")
        return wav_buffer.getvalue()

    def _load_pipeline(self) -> KokoroPipeline:
        """初回利用時だけ重い Kokoro パイプラインを読み込む。"""
        if self._pipeline is not None:
            return self._pipeline
        try:
            from kokoro import KPipeline
        except ImportError as exc:
            raise RuntimeError("Kokoro が未導入です。`uv sync --extra kokoro` を実行してください。") from exc
        try:
            pipeline: KokoroPipeline = KPipeline(lang_code="j", repo_id=self._repo_id)
        except RuntimeError as exc:
            if "unidic/dicdir" in str(exc):
                raise RuntimeError(
                    "Kokoro の日本語辞書が未導入です。`uv run python -m unidic download` を実行してください。"
                ) from exc
            raise
        self._pipeline = pipeline
        return pipeline
