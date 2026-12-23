"""カメラ画像を使った簡易本人照合。"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal, TypedDict

from PIL import Image

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

    from argos.config_groups import AuthSettings


FINGERPRINT_VERSION = 2
SFACE_VERSION = 3
FINGERPRINT_SIZE = 16


class _Cv2Choice(Enum):
    """OpenCV を自動で読み込むことを表す目印。None（使わない）と区別するために使う。"""

    AUTO = "auto"


class FaceSample(TypedDict, total=False):
    """登録済みの顔のサンプル。SFace の特徴量か、明暗の指紋のどちらかを持つ。"""

    embedding: list[float]
    fingerprint: str


@dataclass(frozen=True)
class FaceAuthResult:
    """顔照合の結果。"""

    authenticated: bool
    message: str
    score: float | int | None = None
    image_path: str = ""


@dataclass(frozen=True)
class FaceDetectionResult:
    """顔検出の結果。"""

    available: bool
    face_count: int
    message: str
    boxes: tuple[tuple[int, int, int, int], ...] = ()
    rotation: int = 0


DEFAULT_DETECTOR_MODEL_PATH = "~/.local/share/argos/face-models/face_detection_yunet_2023mar.onnx"
DEFAULT_RECOGNIZER_MODEL_PATH = "~/.local/share/argos/face-models/face_recognition_sface_2021dec.onnx"
DEFAULT_SFACE_THRESHOLD = 0.363
CAPTURE_TIMEOUT_SECONDS = 8


@dataclass(frozen=True)
class FaceCapture:
    """カメラで撮る方法。command の {path} を保存先に置き換えて実行し、撮った画像を rotation 度回す。"""

    command: str
    path: str
    rotation: int = 0


@dataclass(frozen=True)
class FaceDetectionRule:
    """撮った画像に写っていてよい顔の数と、顔を見つけるモデル。"""

    enabled: bool = True
    min_faces: int = 1
    max_faces: int = 1
    detector_model_path: str = DEFAULT_DETECTOR_MODEL_PATH


@dataclass(frozen=True)
class FaceMatchRule:
    """登録画像と同じ人とみなす基準。何枚の登録画像と一致すればよいかも含む。"""

    threshold: int
    min_matches: int
    sface_threshold: float = DEFAULT_SFACE_THRESHOLD
    recognizer_model_path: str = DEFAULT_RECOGNIZER_MODEL_PATH


class FaceAuthVerifier:
    """登録済み画像と現在のカメラ画像を照合する。"""

    def __init__(
        self,
        enabled: bool,
        samples_dir: str,
        capture: FaceCapture,
        matching: FaceMatchRule,
        detection: FaceDetectionRule | None = None,
    ) -> None:
        """顔照合の設定を保持する。"""
        detection = detection or FaceDetectionRule()
        self._enabled = enabled
        self._samples_dir = Path(samples_dir).expanduser()
        self._capture_command = capture.command
        self._capture_path = Path(capture.path).expanduser()
        self._image_rotation = capture.rotation
        self._threshold = matching.threshold
        self._min_matches = max(1, matching.min_matches)
        self._sface_threshold = matching.sface_threshold
        self._recognizer_model_path = Path(matching.recognizer_model_path).expanduser()
        self._detection_enabled = detection.enabled
        self._min_detected_faces = detection.min_faces
        self._max_detected_faces = detection.max_faces
        self._detector_model_path = Path(detection.detector_model_path).expanduser()

    @classmethod
    def from_settings(cls, auth: AuthSettings, *, enabled: bool | None = None) -> FaceAuthVerifier:
        """本人確認の設定から作る。登録や確認の道具は enabled=True で、設定によらず有効にして使う。"""
        return cls(
            auth.face_enabled if enabled is None else enabled,
            auth.face_samples_dir,
            FaceCapture(auth.face_capture_command, auth.face_capture_path, auth.face_image_rotation),
            FaceMatchRule(
                auth.face_threshold, auth.face_min_matches, auth.face_sface_threshold, auth.face_recognizer_model_path
            ),
            FaceDetectionRule(
                auth.face_detection_enabled,
                auth.face_min_detected_faces,
                auth.face_max_detected_faces,
                auth.face_detector_model_path,
            ),
        )

    @property
    def enabled(self) -> bool:
        """顔照合が有効か返す。"""
        return self._enabled

    def verify(self) -> FaceAuthResult:
        """カメラで撮影し、登録済みサンプルと照合する。"""
        if not self._enabled:
            return FaceAuthResult(True, "顔認証は無効です。")
        samples = self._load_samples()
        if not samples:
            return FaceAuthResult(False, "顔認証の登録画像がありません。")
        return self._verify_against(samples)

    def _verify_against(self, samples: list[FaceSample]) -> FaceAuthResult:
        """撮影して顔の数を確かめ、登録済みサンプルと照らし合わせる。"""
        try:
            captured_path = self.capture()
            detection = self.detect(captured_path)
            problem = self._face_count_problem(detection)
            features = None if problem is not None else self._features(captured_path, detection, samples)
        except Exception as exc:
            return FaceAuthResult(False, f"顔認証の撮影に失敗しました。{exc}")
        if features is None:
            return FaceAuthResult(False, problem or "", image_path=str(captured_path))
        return self._match(features, samples, captured_path)

    def _face_count_problem(self, detection: FaceDetectionResult) -> str | None:
        """写っている顔の数が決まりに合わなければ、その理由を返す。"""
        if not detection.available or detection.face_count < self._min_detected_faces:
            return detection.message
        if detection.face_count > self._max_detected_faces:
            return "複数の顔が検出されました。"
        return None

    def _features(self, image_path: Path, detection: FaceDetectionResult, samples: list[FaceSample]) -> list[float] | str:
        """登録済みサンプルと同じ形式で、撮った顔の特徴（SFace の埋め込みか指紋）を作る。"""
        if _has_embedding_samples(samples):
            return self._embedding(image_path)
        return self._fingerprint(image_path, detection)

    def _match(self, features: list[float] | str, samples: list[FaceSample], captured_path: Path) -> FaceAuthResult:
        """特徴を登録済みサンプルと比べ、一致した枚数で本人かを決める。"""
        if isinstance(features, list):
            scores = [cosine_similarity(features, sample["embedding"]) for sample in samples if "embedding" in sample]
            best_score: float = max(scores)
            matches = sum(1 for score in scores if score >= self._sface_threshold)
        else:
            distances = [hamming_distance(features, sample["fingerprint"]) for sample in samples if "fingerprint" in sample]
            best_score = min(distances)
            matches = sum(1 for distance in distances if distance <= self._threshold)
        is_authenticated = matches >= self._min_matches
        message = "顔認証しました。" if is_authenticated else "顔認証に失敗しました。"
        return FaceAuthResult(is_authenticated, message, best_score, str(captured_path))

    def capture(self, output_path: Path | None = None) -> Path:
        """カメラ画像を撮影して保存する。"""
        path = output_path or self._capture_path
        path.parent.mkdir(parents=True, exist_ok=True)
        command = self._capture_command.format(path=str(path))
        subprocess.run(command, shell=True, check=True, timeout=CAPTURE_TIMEOUT_SECONDS)
        rotate_saved_image(path, self._image_rotation)
        return path

    def detect(self, image_path: Path) -> FaceDetectionResult:
        """設定に応じて顔検出を実行する。"""
        if not self._detection_enabled:
            return FaceDetectionResult(True, 1, "顔検出は無効です。")
        return detect_faces(image_path, yunet_model_path=str(self._detector_model_path))

    def enroll(self, image_path: Path, name: str = "owner") -> Path:
        """撮影済み画像を登録サンプルとして保存する。"""
        self._samples_dir.mkdir(parents=True, exist_ok=True)
        detection = self.detect(image_path)
        problem = self._face_count_problem(detection)
        if problem is not None:
            raise ValueError(problem)
        embedding = self._embedding(image_path) if self._sface_available() else None
        fingerprint = "" if embedding is not None else self._fingerprint(image_path, detection)
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        sample_path = self._samples_dir / f"{name}-{timestamp}.json"
        payload = {
            "version": SFACE_VERSION if embedding is not None else FINGERPRINT_VERSION,
            "name": name,
            "created_at": datetime.now().astimezone().isoformat(),
        }
        if embedding is not None:
            payload["embedding"] = embedding
            payload["model"] = "opencv_sface_2021dec"
        else:
            payload["fingerprint"] = fingerprint
        sample_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return sample_path

    def _fingerprint(self, image_path: Path, detection: FaceDetectionResult) -> str:
        """顔検出が有効なら顔領域だけの指紋を返す。"""
        if not self._detection_enabled or not detection.boxes:
            return image_fingerprint(image_path)
        box = max(detection.boxes, key=lambda item: item[2] * item[3])
        return image_fingerprint(image_path, box, detection.rotation)

    def _embedding(self, image_path: Path) -> list[float]:
        """SFaceで顔特徴量を返す。"""
        if not self._sface_available():
            raise RuntimeError("SFaceモデルが未配置です。`uv run scripts/download-face-models.py` を実行してください。")
        cv2 = _load_cv2()
        if cv2 is None or not hasattr(cv2, "FaceRecognizerSF_create"):
            raise RuntimeError("OpenCV SFaceが利用できません。")
        image, faces = _detect_yunet_faces(image_path, self._detector_model_path, cv2)
        if not faces:
            raise RuntimeError("SFace用の顔が検出できません。")
        face = max(faces, key=lambda item: item[2] * item[3])
        recognizer = cv2.FaceRecognizerSF_create(str(self._recognizer_model_path), "")
        aligned = recognizer.alignCrop(image, _cv2_face_array(face))
        feature = recognizer.feature(aligned)
        return [float(value) for value in feature.flatten()]

    def _sface_available(self) -> bool:
        """SFaceモデル一式が配置済みか返す。"""
        return self._detection_enabled and self._detector_model_path.exists() and self._recognizer_model_path.exists()

    def _load_samples(self) -> list[FaceSample]:
        """登録済みサンプルを読み込む。"""
        samples: list[FaceSample] = []
        for sample_path in sorted(self._samples_dir.glob("*.json")):
            try:
                payload = json.loads(sample_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if payload.get("version") == SFACE_VERSION:
                embedding = payload.get("embedding", [])
                if isinstance(embedding, list) and embedding:
                    samples.append({"embedding": [float(value) for value in embedding]})
                continue
            if payload.get("version") != FINGERPRINT_VERSION:
                continue
            fingerprint = payload.get("fingerprint", "")
            if isinstance(fingerprint, str) and fingerprint:
                samples.append({"fingerprint": fingerprint})
        return samples


def image_fingerprint(
    image_path: Path,
    box: tuple[int, int, int, int] | None = None,
    rotation: int = 0,
) -> str:
    """画像を明暗の指紋へ変換する。"""
    with Image.open(image_path) as source:
        image = _rotate_image_for_detection(source.convert("RGB"), rotation)
        if box is not None:
            image = _crop_box_with_margin(image, box)
        gray = image.convert("L").resize((FINGERPRINT_SIZE, FINGERPRINT_SIZE))
    pixels = list(gray.tobytes())
    average = sum(pixels) / len(pixels)
    return "".join("1" if pixel >= average else "0" for pixel in pixels)


def _rotate_image_for_detection(image: Image.Image, rotation: int) -> Image.Image:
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
        rotated = _rotate_image_for_detection(image.convert("RGB"), normalized)
        rotated.save(image_path)


def _crop_box_with_margin(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """顔の矩形に少し余白を付けて切り出す。"""
    x, y, width, height = box
    margin = int(max(width, height) * 0.18)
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
    cv2 = _load_cv2() if cv2_module is _Cv2Choice.AUTO else cv2_module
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
        _image, faces = _detect_yunet_faces(image_path, model_path, cv2)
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


def _detect_yunet_faces(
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


def _cv2_face_array(face: list[float]) -> npt.NDArray[np.float32]:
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


def _load_cv2() -> ModuleType | None:
    """OpenCVを遅延インポートする。"""
    try:
        import cv2
    except ImportError:
        return None
    cv2_module: ModuleType = cv2
    return cv2_module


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


def _has_embedding_samples(samples: list[FaceSample]) -> bool:
    """SFace特徴量サンプルが含まれるか返す。"""
    return any("embedding" in sample for sample in samples)
