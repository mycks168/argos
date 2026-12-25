"""ウェイクワードの学習候補（誤検知と本物の呼びかけ）の保存。

候補には家族や仕事の会話が入るため、判定情報に文字起こしの本文は入れない。
学習には音声だけを使う。
"""

from __future__ import annotations

import json
import shutil
import wave
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from argos.value_types.json_types import JsonObject

HARD_NEGATIVE_DIR_NAME = "hard_negative"
POSITIVE_DIR_NAME = "positive"
SESSION_SUFFIX_LENGTH = 8


def save_false_positive_candidate(
    wav_path: str | Path,
    output_dir: str | Path,
    *,
    reason: str,
    rms: float | None = None,
    detected_at: datetime | None = None,
) -> Path:
    """破棄した音声と判定情報を学習用hard negative候補として保存する。"""
    source = _require_file(wav_path)
    timestamp = detected_at or datetime.now(timezone.utc)
    session_dir = _create_session_dir(output_dir, HARD_NEGATIVE_DIR_NAME, "false-positive", timestamp)
    shutil.copy2(source, session_dir / "sample.wav")
    _write_metadata(
        session_dir,
        {"created_at": timestamp.isoformat(), "reason": reason, "rms": rms, "source_name": source.name},
    )
    return session_dir


def save_positive_candidate(
    wav_path: str | Path,
    output_dir: str | Path,
    *,
    pre_roll_seconds: float,
    score: float | None,
    detected_at: datetime | None = None,
) -> Path:
    """呼びかけと確かめた発話の、検知直前の音声を正例の候補として保存する。

    ウェイクワード後の録音は、先頭に検知直前の pre_roll_seconds 秒を含む。
    その部分だけを切り出し、呼びかけの後に続く依頼の本文は保存しない。
    """
    source = _require_file(wav_path)
    timestamp = detected_at or datetime.now(timezone.utc)
    with wave.open(str(source), "rb") as reader:
        params = reader.getparams()
        frames = reader.readframes(round(params.framerate * pre_roll_seconds))
    session_dir = _create_session_dir(output_dir, POSITIVE_DIR_NAME, "verified", timestamp)
    with wave.open(str(session_dir / "sample.wav"), "wb") as writer:
        writer.setparams(params)
        writer.writeframes(frames)
    _write_metadata(
        session_dir,
        {
            "created_at": timestamp.isoformat(),
            "reason": "wakeword_verified",
            "score": score,
            "pre_roll_seconds": pre_roll_seconds,
        },
    )
    return session_dir


def _require_file(wav_path: str | Path) -> Path:
    """録音ファイルが存在することを確かめて返す。"""
    source = Path(wav_path)
    if not source.is_file():
        raise FileNotFoundError(f"候補の録音ファイルが見つかりません: {source}")
    return source


def _create_session_dir(output_dir: str | Path, kind_dir_name: str, prefix: str, timestamp: datetime) -> Path:
    """候補1件を置くディレクトリを作る。"""
    session_name = f"{prefix}-{timestamp:%Y%m%dT%H%M%SZ}-{uuid4().hex[:SESSION_SUFFIX_LENGTH]}"
    session_dir = Path(output_dir).expanduser() / kind_dir_name / session_name
    session_dir.mkdir(parents=True, exist_ok=False)
    return session_dir


def _write_metadata(session_dir: Path, metadata: JsonObject) -> None:
    """判定情報を metadata.json に書く。"""
    (session_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
