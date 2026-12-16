"""ウェイクワードと VAD で使う、小さな ONNX モデルの推論セッションを作る。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# 警告以上を出さない。Raspberry Pi では GPU を探しに行った警告が起動のたびに出るため
_LOG_SEVERITY_ERROR_ONLY = 3


def create_cpu_session(path: str | Path) -> Any:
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
    return onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"], sess_options=options)
