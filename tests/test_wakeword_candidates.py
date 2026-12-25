import json
import wave
from datetime import datetime, timezone

import pytest

from argos.services.wakeword.candidates import (
    save_false_positive_candidate,
    save_positive_candidate,
)

SAMPLE_RATE_HZ = 16000


def write_pcm16_frames_wav(path, seconds: float) -> None:
    """フレームごとに値が変わる16bit monoのWAVを書く。"""
    frame_count = round(SAMPLE_RATE_HZ * seconds)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(SAMPLE_RATE_HZ)
        writer.writeframes(b"".join((index % 1000).to_bytes(2, "little") for index in range(frame_count)))


def test_save_false_positive_candidate_writes_audio_and_metadata(tmp_path):
    """誤検知候補の音声と判定情報をtrainer互換の配置へ保存し、文字起こしの本文は残さない。"""
    source = tmp_path / "recording.wav"
    source.write_bytes(b"RIFF-test-audio")
    detected_at = datetime(2026, 7, 11, 1, 2, 3, tzinfo=timezone.utc)

    saved_dir = save_false_positive_candidate(
        source,
        tmp_path / "candidates",
        reason="wakeword_missing",
        rms=123.4,
        detected_at=detected_at,
    )

    assert saved_dir.parent == tmp_path / "candidates" / "hard_negative"
    assert saved_dir.name.startswith("false-positive-20260711T010203Z-")
    assert (saved_dir / "sample.wav").read_bytes() == source.read_bytes()
    metadata = json.loads((saved_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata == {
        "created_at": "2026-07-11T01:02:03+00:00",
        "reason": "wakeword_missing",
        "rms": 123.4,
        "source_name": "recording.wav",
    }


def test_save_false_positive_candidate_rejects_missing_audio(tmp_path):
    """元音声が無い場合は空の候補ディレクトリを作らず失敗する。"""
    with pytest.raises(FileNotFoundError, match="録音ファイルが見つかりません"):
        save_false_positive_candidate(
            tmp_path / "missing.wav",
            tmp_path / "candidates",
            reason="stt_empty",
        )

    assert not (tmp_path / "candidates").exists()


def test_save_positive_candidate_keeps_only_pre_roll(tmp_path):
    """正例の候補は録音の先頭（検知直前）だけを切り出し、後ろの依頼の本文は残さない。"""
    source = tmp_path / "recording.wav"
    write_pcm16_frames_wav(source, seconds=5.0)
    detected_at = datetime(2026, 12, 15, 1, 2, 3, tzinfo=timezone.utc)

    saved_dir = save_positive_candidate(
        source, tmp_path / "candidates", pre_roll_seconds=3.0, score=0.42, detected_at=detected_at
    )

    assert saved_dir.parent == tmp_path / "candidates" / "positive"
    assert saved_dir.name.startswith("verified-20261215T010203Z-")
    with wave.open(str(saved_dir / "sample.wav"), "rb") as saved, wave.open(str(source), "rb") as original:
        assert saved.getframerate() == SAMPLE_RATE_HZ
        assert saved.getnframes() == SAMPLE_RATE_HZ * 3
        assert saved.readframes(saved.getnframes()) == original.readframes(SAMPLE_RATE_HZ * 3)
    metadata = json.loads((saved_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata == {
        "created_at": "2026-12-15T01:02:03+00:00",
        "reason": "wakeword_verified",
        "score": 0.42,
        "pre_roll_seconds": 3.0,
    }


def test_save_positive_candidate_rejects_missing_audio(tmp_path):
    """元音声が無い場合は失敗する。"""
    with pytest.raises(FileNotFoundError, match="録音ファイルが見つかりません"):
        save_positive_candidate(tmp_path / "missing.wav", tmp_path / "candidates", pre_roll_seconds=3.0, score=None)
