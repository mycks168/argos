"""ウェイクワードのスコアを、新しく入った音声の分だけ計算して出す。

直近2秒を毎回すべて計算し直すと、0.25秒ごとの判定で前回と同じ計算を8割ほど繰り返すことになり、
Raspberry Pi 5 でも CPU を1コア半ほど使い続ける。ここでは 80ms（1280 サンプル）ごとに
メル特徴量1チャンク分と音声埋め込み1つだけを計算し、分類器は判定するときだけ動かす。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING

from argos.value_types.array_types import FloatArray

if TYPE_CHECKING:
    import numpy.typing as npt

CHUNK_SAMPLES = 1280
# メル特徴量モデルは窓の長さぶん先頭を消費するため、直前の音声を足して渡すと
# 1280 サンプルからちょうど 8 フレームが得られる
MEL_CONTEXT_SAMPLES = 480
EMBEDDING_WINDOW_FRAMES = 76
EMBEDDING_STRIDE_FRAMES = 8
CLASSIFIER_EMBEDDINGS = 16
PCM16_FULL_SCALE = 32768.0

# 波形（1次元 float32）→ 正規化済みメル特徴量（…×32）
MelFunction = Callable[[FloatArray], FloatArray]
# メル特徴量の窓（件数×76×32）→ 音声埋め込み（件数×96）
EmbeddingFunction = Callable[[FloatArray], FloatArray]
# 音声埋め込みの並び（1×16×96）→ スコア
ClassifierFunction = Callable[[FloatArray], float]


class StreamingWakeWordScorer:
    """16kHz の PCM16 を少しずつ受け取り、特徴量を積み上げてスコアを出す。"""

    def __init__(self, mel: MelFunction, embedding: EmbeddingFunction, classifier: ClassifierFunction) -> None:
        """3段のモデルを受け取り、特徴量の履歴を空で初期化する。"""
        self._mel = mel
        self._embedding = embedding
        self._classifier = classifier
        self.reset()

    def reset(self) -> None:
        """特徴量の履歴を捨てる。録音の後など、それまでの音声を判定に使わないときに呼ぶ。"""
        import numpy as np

        self._pending = np.zeros(0, dtype=np.float32)
        self._previous_tail = np.zeros(MEL_CONTEXT_SAMPLES, dtype=np.float32)
        self._mel_frames: deque[FloatArray] = deque(maxlen=EMBEDDING_WINDOW_FRAMES)
        self._frames_since_embedding = 0
        self._embeddings: deque[FloatArray] = deque(maxlen=CLASSIFIER_EMBEDDINGS)

    def push(self, samples_pcm16: npt.ArrayLike) -> None:
        """PCM16 の音声を足す。1280 サンプルたまるごとに特徴量を計算する。"""
        import numpy as np

        audio = np.asarray(samples_pcm16, dtype=np.float32).reshape(-1) / PCM16_FULL_SCALE
        self._pending = np.concatenate([self._pending, audio])
        while len(self._pending) >= CHUNK_SAMPLES:
            chunk, self._pending = self._pending[:CHUNK_SAMPLES], self._pending[CHUNK_SAMPLES:]
            self._append_mel_frames(chunk)
            self._append_embedding_if_ready()

    def score(self) -> float:
        """今の履歴でスコアを返す。音声埋め込みがそろうまで（約2秒）は 0 を返す。"""
        import numpy as np

        if len(self._embeddings) < CLASSIFIER_EMBEDDINGS:
            return 0.0
        sequence = np.stack(list(self._embeddings))[np.newaxis, :, :].astype(np.float32)
        return float(self._classifier(sequence))

    def _append_mel_frames(self, chunk: FloatArray) -> None:
        """直前の音声を足してメル特徴量を計算し、履歴へ足す。"""
        import numpy as np

        audio = np.concatenate([self._previous_tail, chunk])
        self._previous_tail = audio[-MEL_CONTEXT_SAMPLES:]
        mel = np.asarray(self._mel(audio))
        frames = mel.reshape(-1, mel.shape[-1])
        for frame in frames:
            self._mel_frames.append(frame.astype(np.float32))
        self._frames_since_embedding += len(frames)

    def _append_embedding_if_ready(self) -> None:
        """メル特徴量がストライド分たまっていれば、音声埋め込みを1つ足す。"""
        import numpy as np

        if len(self._mel_frames) < EMBEDDING_WINDOW_FRAMES or self._frames_since_embedding < EMBEDDING_STRIDE_FRAMES:
            return
        self._frames_since_embedding = 0
        window = np.stack(list(self._mel_frames))[np.newaxis, :, :]
        embedding = np.asarray(self._embedding(window)).reshape(-1)
        self._embeddings.append(embedding.astype(np.float32))
