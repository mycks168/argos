"""カメラ画像から顔の位置を探す（YuNet、なければ Haar カスケード）。向きの補正も含む。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal

from PIL import Image

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt



# 顔の矩形の外側に足す余白（顔の大きさに対する割合）。髪や輪郭まで含めて特徴を取るため
FACE_CROP_MARGIN_RATIO = 0.18

class _Cv2Choice(Enum):
    """OpenCV を自動で読み込むことを表す目印。None（使わない）と区別するために使う。"""

    AUTO = "auto"


@dataclass(frozen=True)
class FaceDetectionResult:
    """顔検出の結果。"""

    available: bool
    face_count: int
    message: str
    boxes: tuple[tuple[int, int, int, int], ...] = ()
    rotation: int = 0


def rotate_image_for_detection(image: Image.Image, rotation: int) -> Image.Image:
    """OpenCV検出時と同じ向きにPillow画像を回転する。"""
    if rotation == 90:
        return image.rotate(-90, expand=True)
    if rotation == 180:
        return image.rotate(180, expand=True)
    if rotation == 270:
        return image.rotate(90, expand=True)
    return image


def rotate_saved_image(image_path: Path, rotation: int) -> None:
    """撮影画像を指定角度で回転して上書き保存する。"""
    normalized = rotation % 360
    if normalized == 0:
        return
    if normalized not in (90, 180, 270):
        raise ValueError("画像回転は 0, 90, 180, 270 のいずれかで指定してください。")
    with Image.open(image_path) as image:
        rotated = rotate_image_for_detection(image.convert("RGB"), normalized)
        rotated.save(image_path)


def crop_box_with_margin(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """顔の矩形に少し余白を付けて切り出す。"""
    x, y, width, height = box
    margin = int(max(width, height) * FACE_CROP_MARGIN_RATIO)
    left = max(0, x - margin)
    top = max(0, y - margin)
    right = min(image.width, x + width + margin)
    bottom = min(image.height, y + height + margin)
    return image.crop((left, top, right, bottom))


def detect_faces(
    image_path: Path,
    cv2_module: ModuleType | None | Literal[_Cv2Choice.AUTO] = _Cv2Choice.AUTO,
    yunet_model_path: str = "",
) -> FaceDetectionResult:
    """OpenCVで画像内の顔数を検出する。YuNet のモデルがあればそちらを、なければ Haar 分類器を使う。"""
    cv2 = load_cv2() if cv2_module is _Cv2Choice.AUTO else cv2_module
    if cv2 is None:
        return FaceDetectionResult(False, 0, "OpenCVが未導入のため顔検出できません。")
    model_path = Path(yunet_model_path).expanduser() if yunet_model_path else None
    if model_path is not None and model_path.exists() and hasattr(cv2, "FaceDetectorYN_create"):
        return _detect_faces_with_yunet(image_path, model_path, cv2)
    return _detect_faces_with_cascade(image_path, cv2)


def _detected(boxes: tuple[tuple[int, int, int, int], ...], rotation: int = 0) -> FaceDetectionResult:
    """見つかった顔の枠から、検出の結果を作る。"""
    if not boxes:
        return FaceDetectionResult(True, 0, "顔が検出できません。")
    return FaceDetectionResult(True, len(boxes), f"顔を{len(boxes)}件検出しました。", boxes, rotation)


def _detect_faces_with_yunet(image_path: Path, model_path: Path, cv2: ModuleType) -> FaceDetectionResult:
    """YuNet で顔を探す。"""
    try:
        _image, faces = detect_yunet_faces(image_path, model_path, cv2)
    except ValueError as exc:
        return FaceDetectionResult(False, 0, str(exc))
    return _detected(tuple((int(face[0]), int(face[1]), int(face[2]), int(face[3])) for face in faces))


def _detect_faces_with_cascade(image_path: Path, cv2: ModuleType) -> FaceDetectionResult:
    """Haar 分類器で顔を探す。横向きに撮れた画像にも対応するため、回転させた候補も順に試す。"""
    image = cv2.imread(str(image_path))
    if image is None:
        return FaceDetectionResult(False, 0, "顔検出用の画像を読み込めません。")
    cascade_path = str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_alt2.xml")
    classifier = cv2.CascadeClassifier(cascade_path)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if hasattr(cv2, "equalizeHist"):
        gray = cv2.equalizeHist(gray)
    for rotation, candidate in _face_detection_candidates(gray, cv2):
        faces = classifier.detectMultiScale(candidate, scaleFactor=1.03, minNeighbors=3, minSize=(50, 50))
        significant_faces = _significant_faces(faces)
        if significant_faces:
            return _detected(tuple(significant_faces), rotation)
    return _detected(())


def detect_yunet_faces(
    image_path: Path, model_path: Path, cv2: ModuleType
) -> tuple[npt.NDArray[np.uint8], list[list[float]]]:
    """YuNetで顔候補を検出する。"""
    image = cv2.imread(str(image_path))
    if image is None:
        raise ValueError("顔検出用の画像を読み込めません。")
    height, width = image.shape[:2]
    detector = cv2.FaceDetectorYN_create(str(model_path), "", (width, height), 0.9, 0.3, 5000)
    _retval, faces = detector.detect(image)
    if faces is None:
        return image, []
    return image, [[float(value) for value in face] for face in faces]


def cv2_face_array(face: list[float]) -> npt.NDArray[np.float32]:
    """SFaceへ渡す顔配列を作る。"""
    import numpy as np

    return np.array(face, dtype="float32")


def _significant_faces(faces: Iterable[Sequence[float]]) -> list[tuple[int, int, int, int]]:
    """最大顔に近い大きさの検出だけを残す。"""
    boxes = [(int(face[0]), int(face[1]), int(face[2]), int(face[3])) for face in faces]
    if not boxes:
        return []
    largest_area = max(width * height for _x, _y, width, height in boxes)
    return [box for box in boxes if box[2] * box[3] >= largest_area * 0.8]


def _face_detection_candidates(
    gray_image: npt.NDArray[np.uint8], cv2: ModuleType
) -> list[tuple[int, npt.NDArray[np.uint8]]]:
    """回転した画像候補を返す。"""
    if not hasattr(cv2, "rotate"):
        return [(0, gray_image)]
    return [
        (0, gray_image),
        (90, cv2.rotate(gray_image, cv2.ROTATE_90_CLOCKWISE)),
        (180, cv2.rotate(gray_image, cv2.ROTATE_180)),
        (270, cv2.rotate(gray_image, cv2.ROTATE_90_COUNTERCLOCKWISE)),
    ]


def load_cv2() -> ModuleType | None:
    """OpenCVを遅延インポートする。"""
    try:
        import cv2
    except ImportError:
        return None
    cv2_module: ModuleType = cv2
    return cv2_module
