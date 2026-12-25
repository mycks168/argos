"""カメラ画像を使った簡易本人照合。"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:

    from argos.config.groups import AuthSettings
from argos.services.auth.face_detection import (
    FaceDetectionResult,
    cv2_face_array,
    detect_faces,
    detect_yunet_faces,
    load_cv2,
    rotate_saved_image,
)
from argos.services.auth.face_features import (
    cosine_similarity,
    hamming_distance,
    image_fingerprint,
)

FINGERPRINT_VERSION = 2
SFACE_VERSION = 3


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
        cv2 = load_cv2()
        if cv2 is None or not hasattr(cv2, "FaceRecognizerSF_create"):
            raise RuntimeError("OpenCV SFaceが利用できません。")
        image, faces = detect_yunet_faces(image_path, self._detector_model_path, cv2)
        if not faces:
            raise RuntimeError("SFace用の顔が検出できません。")
        face = max(faces, key=lambda item: item[2] * item[3])
        recognizer = cv2.FaceRecognizerSF_create(str(self._recognizer_model_path), "")
        aligned = recognizer.alignCrop(image, cv2_face_array(face))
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


def _has_embedding_samples(samples: list[FaceSample]) -> bool:
    """SFace特徴量サンプルが含まれるか返す。"""
    return any("embedding" in sample for sample in samples)
