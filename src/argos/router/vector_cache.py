"""ツールの説明文から作ったベクトルを、次の起動でも使えるようファイルに残す。"""

from __future__ import annotations

import logging
import os
import zipfile
from pathlib import Path

import numpy as np

from argos.router.embedding_client import Vectors

log = logging.getLogger(__name__)


class VectorCache:
    """文とベクトルの組を1つのファイルに保存する。モデルが違う保存分は使わない。"""

    def __init__(self, path: Path, model: str) -> None:
        """保存先と、ベクトルを作るモデルの名前を受け取る。"""
        self._path = path
        self._model = model

    def load(self) -> dict[str, Vectors]:
        """保存してあるベクトルを、文で引ける辞書で返す。なければ空、壊れていても空にして作り直させる。"""
        try:
            with np.load(self._path, allow_pickle=False) as saved:
                if str(saved["model"]) != self._model:
                    return {}
                return dict(zip(saved["texts"].tolist(), saved["vectors"], strict=True))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile) as exc:
            log.warning("保存したベクトルを読めないため、作り直します: %s: %s", self._path, exc)
            return {}

    def save(self, vectors: dict[str, Vectors]) -> None:
        """ベクトルを保存する。途中で止まっても壊れたファイルを残さないよう、別名で書いてから入れ替える。"""
        temporary = self._path.with_suffix(".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("wb") as output:
                np.savez(output, model=np.array(self._model), texts=np.array(list(vectors)), vectors=np.stack(list(vectors.values())))
            os.replace(temporary, self._path)
        except OSError as exc:
            log.warning("ベクトルを保存できませんでした（次の起動で作り直します）: %s: %s", self._path, exc)
