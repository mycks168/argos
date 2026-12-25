"""顔の特徴（明暗の指紋・SFace の埋め込み）と、登録した見本との近さの計算。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image

if TYPE_CHECKING:

    pass
from argos.services.auth.face_detection import (
    crop_box_with_margin,
    rotate_image_for_detection,
)

FINGERPRINT_SIZE = 16


def image_fingerprint(
    image_path: Path,
    box: tuple[int, int, int, int] | None = None,
    rotation: int = 0,
) -> str:
    """画像を明暗の指紋へ変換する。"""
    with Image.open(image_path) as source:
        image = rotate_image_for_detection(source.convert("RGB"), rotation)
        if box is not None:
            image = crop_box_with_margin(image, box)
        gray = image.convert("L").resize((FINGERPRINT_SIZE, FINGERPRINT_SIZE))
    pixels = list(gray.tobytes())
    average = sum(pixels) / len(pixels)
    return "".join("1" if pixel >= average else "0" for pixel in pixels)


def hamming_distance(left: str, right: str) -> int:
    """2つの指紋の差分ビット数を返す。"""
    if len(left) != len(right):
        return max(len(left), len(right))
    return sum(1 for left_bit, right_bit in zip(left, right, strict=True) if left_bit != right_bit)


def cosine_similarity(left: list[float], right: list[float]) -> float:
    """2つのSFace特徴量のコサイン類似度を返す。"""
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(left_value * right_value for left_value, right_value in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)
