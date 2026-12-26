#!/usr/bin/env python3
"""カメラで1枚撮影して顔検出結果を確認する。"""

from __future__ import annotations

import shutil
from pathlib import Path

from argos.config.loading import load_settings
from argos.services.auth.face_auth import FaceAuthVerifier
from argos.services.dashboard.server_config import DEFAULT_CAMERA_SNAPSHOT_PATH


def main() -> None:
    """設定に従って撮影し、顔検出結果を標準出力へ出す。"""
    settings = load_settings()
    verifier = FaceAuthVerifier.from_settings(settings.auth, enabled=True)
    image_path = verifier.capture()
    detection = verifier.detect(image_path)
    DEFAULT_CAMERA_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(image_path, DEFAULT_CAMERA_SNAPSHOT_PATH)
    print(f"画像: {Path(image_path)}")
    print(f"顔検出: {detection.face_count}件")
    print(detection.message)


if __name__ == "__main__":
    main()
