"""新しく入った音声の分だけ計算するスコア計算器のテスト。"""

import numpy as np

from argos.services.wakeword.streaming_scorer import (
    CHUNK_SAMPLES,
    CLASSIFIER_EMBEDDINGS,
    EMBEDDING_STRIDE_FRAMES,
    EMBEDDING_WINDOW_FRAMES,
    MEL_CONTEXT_SAMPLES,
    StreamingWakeWordScorer,
)

FRAMES_PER_CHUNK = 8


class Recorder:
    """各段のモデルに渡された入力を記録し、決まった形の出力を返す。"""

    def __init__(self):
        self.mel_inputs = []
        self.embedding_inputs = []
        self.classifier_inputs = []

    def mel(self, audio):
        self.mel_inputs.append(audio)
        # 実際のメル特徴量モデルと同じく、1280 サンプル＋前置きから 8 フレームを返す
        return np.full((1, FRAMES_PER_CHUNK, 32), len(self.mel_inputs), dtype=np.float32)

    def embedding(self, windows):
        self.embedding_inputs.append(windows)
        return np.full((windows.shape[0], 96), len(self.embedding_inputs), dtype=np.float32)

    def classifier(self, sequence):
        self.classifier_inputs.append(sequence)
        return 0.42


def _chunks_until_ready():
    """スコアが出せるまでに要るチャンク数。"""
    first_embedding = EMBEDDING_WINDOW_FRAMES // FRAMES_PER_CHUNK + 1
    return first_embedding + (CLASSIFIER_EMBEDDINGS - 1) * EMBEDDING_STRIDE_FRAMES // FRAMES_PER_CHUNK


def test_scorer_returns_zero_until_embeddings_are_ready():
    """音声埋め込みが 16 個そろうまではスコアを 0 にし、分類器を動かさない。"""
    models = Recorder()
    scorer = StreamingWakeWordScorer(models.mel, models.embedding, models.classifier)

    scorer.push(np.zeros(CHUNK_SAMPLES * (_chunks_until_ready() - 1), dtype=np.int16))
    assert scorer.score() == 0.0
    assert models.classifier_inputs == []

    scorer.push(np.zeros(CHUNK_SAMPLES, dtype=np.int16))
    assert scorer.score() == 0.42
    assert models.classifier_inputs[0].shape == (1, CLASSIFIER_EMBEDDINGS, 96)


def test_scorer_computes_only_new_audio():
    """1 チャンクごとにメル特徴量を 1 回、ストライドごとに音声埋め込みを 1 つだけ計算する。"""
    models = Recorder()
    scorer = StreamingWakeWordScorer(models.mel, models.embedding, models.classifier)

    scorer.push(np.zeros(CHUNK_SAMPLES * 40, dtype=np.int16))

    assert len(models.mel_inputs) == 40
    assert all(len(audio) == MEL_CONTEXT_SAMPLES + CHUNK_SAMPLES for audio in models.mel_inputs)
    assert len(models.embedding_inputs) == 40 - EMBEDDING_WINDOW_FRAMES // FRAMES_PER_CHUNK
    assert all(window.shape == (1, EMBEDDING_WINDOW_FRAMES, 32) for window in models.embedding_inputs)


def test_scorer_buffers_partial_chunks_and_carries_context():
    """チャンクに満たない音声はためておき、前のチャンクの末尾を次のメル特徴量の前置きにする。"""
    models = Recorder()
    scorer = StreamingWakeWordScorer(models.mel, models.embedding, models.classifier)
    audio = np.arange(CHUNK_SAMPLES * 2, dtype=np.int16)

    scorer.push(audio[:1000])
    assert models.mel_inputs == []
    scorer.push(audio[1000:])

    assert len(models.mel_inputs) == 2
    expected_tail = audio[CHUNK_SAMPLES - MEL_CONTEXT_SAMPLES : CHUNK_SAMPLES].astype(np.float32) / 32768.0
    np.testing.assert_allclose(models.mel_inputs[1][:MEL_CONTEXT_SAMPLES], expected_tail)


def test_scorer_reset_discards_history():
    """リセットすると、それまでの特徴量を判定に使わない。"""
    models = Recorder()
    scorer = StreamingWakeWordScorer(models.mel, models.embedding, models.classifier)
    scorer.push(np.zeros(CHUNK_SAMPLES * _chunks_until_ready(), dtype=np.int16))
    assert scorer.score() == 0.42

    scorer.reset()

    assert scorer.score() == 0.0
