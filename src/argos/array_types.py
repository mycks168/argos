"""音声や特徴量を入れる numpy 配列の型。

numpy は実行時に重いので、型を確かめるときだけ読み込む。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

# 音声の標本や、モデルが返す確率・特徴量（32ビット浮動小数）。
FloatArray: TypeAlias = "npt.NDArray[np.float32]"
