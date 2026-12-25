"""ウェイクワードの判定モデル（メル特徴量・音声埋め込み・分類器）と、その読み込みに要る準備。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from argos.services.wakeword.onnx_session import create_cpu_session
from argos.services.wakeword.streaming_scorer import StreamingWakeWordScorer

if TYPE_CHECKING:
    from argos.value_types.array_types import FloatArray

log = logging.getLogger(__name__)


class SpeechEmbedder(Protocol):
    """メル特徴量ウィンドウから音声埋め込みを返す部品の形。"""

    def __call__(self, mel_windows: FloatArray) -> FloatArray:
        """96次元の音声埋め込みを返す。"""


class MelSpectrogramFrontend:  # pragma: no cover
    """melspectrogram.onnxで波形をメル特徴量へ変換する。"""

    def __init__(self, onnx_path: str | Path) -> None:
        """ONNX Runtimeセッションを初期化する。"""

        path = Path(onnx_path)
        if not path.exists():
            raise FileNotFoundError(f"メル特徴量モデルが見つかりません: {path}")
        self._session = create_cpu_session(path)
        self._input_name = self._session.get_inputs()[0].name

    def __call__(self, audio: FloatArray) -> FloatArray:
        """16kHz float32波形から正規化済みメル特徴量を返す。"""
        import numpy as np

        if audio.ndim == 1:
            audio = audio[np.newaxis, :]
        results = []
        for index in range(audio.shape[0]):
            chunk = audio[index : index + 1].astype(np.float32)
            results.append(self._session.run(None, {self._input_name: chunk})[0])
        mel = np.concatenate(results, axis=0)
        if mel.ndim == 4:
            mel = mel[:, 0, :, :]
        return mel / 10.0 + 2.0


class SpeechEmbedding:  # pragma: no cover
    """embedding_model.onnxでメル特徴量を音声埋め込みへ変換する。"""

    def __init__(self, onnx_path: str | Path) -> None:
        """ONNX Runtimeセッションを初期化する。"""

        path = Path(onnx_path)
        if not path.exists():
            raise FileNotFoundError(f"音声埋め込みモデルが見つかりません: {path}")
        self._session = create_cpu_session(path)
        self._input_name = self._session.get_inputs()[0].name

    def __call__(self, mel_windows: FloatArray) -> FloatArray:
        """メル特徴量ウィンドウから96次元埋め込みを返す。"""
        import numpy as np

        if mel_windows.ndim == 3:
            mel_windows = mel_windows[..., np.newaxis]
        outputs = self._session.run(None, {self._input_name: mel_windows.astype(np.float32)})
        return outputs[0].squeeze(axis=(1, 2))


class HailoSpeechEmbedding:  # pragma: no cover
    """Hailo-8で音声埋め込みHEFを実行する。"""

    def __init__(self, hef_path: str | Path) -> None:
        """HailoRTの仮想デバイスと推論パイプラインを初期化する。"""
        import sys

        try:
            import hailo_platform  # noqa: F401
        except ModuleNotFoundError:
            system_packages = "/usr/lib/python3/dist-packages"
            if system_packages not in sys.path:
                sys.path.append(system_packages)
        from hailo_platform import (
            HEF,
            ConfigureParams,
            FormatType,
            HailoStreamInterface,
            InferVStreams,
            InputVStreamParams,
            OutputVStreamParams,
            VDevice,
        )

        path = Path(hef_path)
        if not path.exists():
            raise FileNotFoundError(f"Hailo音声埋め込みモデルが見つかりません: {path}")
        hef = HEF(str(path))
        self._device = VDevice()
        configure_params = ConfigureParams.create_from_hef(hef, HailoStreamInterface.PCIe)
        self._network_group = self._device.configure(hef, configure_params)[0]
        self._input_params = InputVStreamParams.make(self._network_group, format_type=FormatType.FLOAT32)
        self._output_params = OutputVStreamParams.make(self._network_group, format_type=FormatType.FLOAT32)
        self._input_name = next(iter(self._input_params))
        self._output_name = next(iter(self._output_params))
        self._activation = self._network_group.activate()
        self._activation.__enter__()
        self._pipeline = InferVStreams(self._network_group, self._input_params, self._output_params)
        self._pipeline.__enter__()

    def __call__(self, mel_windows: FloatArray) -> FloatArray:
        """メル特徴量をHailoへまとめて送り、96次元埋め込みを返す。"""
        import numpy as np

        if mel_windows.ndim == 3:
            mel_windows = mel_windows[..., np.newaxis]
        outputs = self._pipeline.infer({self._input_name: mel_windows.astype(np.float32)})
        # Hailo の出力は型情報がないため、分類器が受け取る float32 の配列として揃える
        return np.asarray(outputs[self._output_name], dtype=np.float32).reshape(mel_windows.shape[0], 96)

    def close(self) -> None:
        """HailoRTの推論パイプラインと仮想デバイスを閉じる。"""
        pipeline = getattr(self, "_pipeline", None)
        if pipeline is not None:
            pipeline.__exit__(None, None, None)
            self._pipeline = None
        activation = getattr(self, "_activation", None)
        if activation is not None:
            activation.__exit__(None, None, None)
            self._activation = None
        device = getattr(self, "_device", None)
        if device is not None:
            device.release()
            self._device = None

    def __del__(self) -> None:
        """破棄時にHailoRTリソースを解放する。"""
        self.close()


class LiveKitWakeWordModel:  # pragma: no cover
    """LiveKit wakewordの3段ONNX推論を実行する。"""

    def __init__(
        self,
        classifier_path: str | Path,
        mel_path: str | Path,
        embedding_path: str | Path,
        embedding_hef_path: str | Path = "",
    ) -> None:
        """前処理モデルと分類器を読み込む。"""

        classifier = Path(classifier_path)
        if not classifier.exists():
            raise FileNotFoundError(f"ウェイクワード分類器が見つかりません: {classifier}")
        self._mel_frontend = MelSpectrogramFrontend(mel_path)
        self._speech_embedding: SpeechEmbedder
        if str(embedding_hef_path).strip():
            self._speech_embedding = HailoSpeechEmbedding(embedding_hef_path)
            log.info("ウェイクワード音声埋め込みにHailoを使用します: %s", embedding_hef_path)
        else:
            self._speech_embedding = SpeechEmbedding(embedding_path)
        self._classifier = create_cpu_session(classifier)
        self._classifier_input_name = self._classifier.get_inputs()[0].name

    def create_scorer(self) -> StreamingWakeWordScorer:
        """このモデルで、新しく入った音声の分だけ計算するスコア計算器を作る。"""
        return StreamingWakeWordScorer(self._mel_frontend, self._speech_embedding, self._classify)

    def _classify(self, embeddings: FloatArray) -> float:
        """音声埋め込みの並び（1×16×96）から、検知スコアを返す。"""
        outputs = self._classifier.run(None, {self._classifier_input_name: embeddings})
        return float(outputs[0][0, 0])


def load_default_threshold(model_dir: str | Path, fallback: float) -> float:
    """設定値のしきい値を返す。

    学習時の評価JSONは検証用の参考値なので、常時監視では自動採用しない。
    """
    eval_path = Path(model_dir) / "argos_eval.json"
    if not eval_path.exists():
        return fallback
    try:
        json.loads(eval_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback
    return fallback


def ensure_wakeword_library_path() -> None:
    """ONNX Runtime共有ライブラリの探索パスを必要なら補う。"""
    if os.getenv("ARGOS_WAKEWORD_LD_READY") == "1":
        return
    try:
        import onnxruntime
    except Exception:
        return
    capi_dir = str(Path(onnxruntime.__file__).resolve().parent / "capi")
    current = os.environ.get("LD_LIBRARY_PATH", "")
    if capi_dir in current.split(":"):
        return
    os.environ["LD_LIBRARY_PATH"] = f"{capi_dir}:{current}" if current else capi_dir
