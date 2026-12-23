"""ウェイクワードと VAD で使う、小さな ONNX モデルの推論セッションを作る。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

# 警告以上を出さない。Raspberry Pi では GPU を探しに行った警告が起動のたびに出るため
_LOG_SEVERITY_ERROR_ONLY = 3


class OnnxInput(Protocol):
    """推論セッションの入力の1つ。"""

    name: str


class OnnxSession(Protocol):
    """ARGOS が使う推論セッションの操作（onnxruntime.InferenceSession の一部）。"""

    def get_inputs(self) -> Sequence[OnnxInput]:
        """入力の一覧を返す。"""

    def run(
        self, output_names: None, input_feed: Mapping[str, npt.NDArray[np.float32]]
    ) -> list[npt.NDArray[np.float32]]:
        """入力を与えて推論し、すべての出力を返す。"""


def create_cpu_session(path: str | Path) -> OnnxSession:
    """計算用スレッド 1 本で動く CPU の推論セッションを作る。

    既定のままだと、コアの数だけ計算用スレッドができ、仕事を待つ間も回り続ける（スピン待ち）。
    80ms ごとに小さな計算を呼ぶウェイクワードでは、これだけで CPU を 1 コア以上使い続けるため、1 本にする。
    1 本でも 1 回の計算は数 ms で、並列にするより速い。
    """
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.inter_op_num_threads = 1
    options.intra_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    options.log_severity_level = _LOG_SEVERITY_ERROR_ONLY
    session: OnnxSession = onnxruntime.InferenceSession(
        str(path), providers=["CPUExecutionProvider"], sess_options=options
    )
    return session
