"""ウェイクワード用の ONNX 推論セッションの作り方のテスト。"""

import onnxruntime

from argos.services.wakeword.onnx_session import create_cpu_session


def test_create_cpu_session_uses_single_thread(monkeypatch, tmp_path):
    """計算用スレッドを 1 本にし、CPU で動かす。"""
    created = {}

    def fake_session(path, providers, sess_options):
        created.update(path=path, providers=providers, options=sess_options)
        return "session"

    monkeypatch.setattr(onnxruntime, "InferenceSession", fake_session)

    assert create_cpu_session(tmp_path / "model.onnx") == "session"
    assert created["path"] == str(tmp_path / "model.onnx")
    assert created["providers"] == ["CPUExecutionProvider"]
    assert created["options"].intra_op_num_threads == 1
    assert created["options"].inter_op_num_threads == 1
