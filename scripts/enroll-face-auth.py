#!/usr/bin/env python3
"""顔認証用の登録画像を撮影する。"""

from __future__ import annotations

import argparse

from argos.config.loading import load_settings
from argos.services.auth.face_auth import FaceAuthVerifier


def main() -> None:
    """設定に従ってカメラ撮影し、顔認証サンプルを保存する。"""
    parser = argparse.ArgumentParser(description="ARGOS 顔認証サンプル登録")
    parser.add_argument("--name", default="owner", help="登録名")
    parser.add_argument("--count", type=int, default=5, help="撮影する枚数")
    args = parser.parse_args()

    settings = load_settings()
    verifier = FaceAuthVerifier.from_settings(settings.auth, enabled=True)
    for index in range(args.count):
        image_path = verifier.capture()
        detection = verifier.detect(image_path)
        if not detection.available or detection.face_count != 1:
            print(f"{index + 1}/{args.count}: 登録しませんでした。{detection.message}")
            continue
        sample_path = verifier.enroll(image_path, args.name)
        print(f"{index + 1}/{args.count}: {sample_path}")


if __name__ == "__main__":
    main()
