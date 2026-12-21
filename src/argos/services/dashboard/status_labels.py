"""ARGOS の動作状態の種類と、画面に出す表示名。

本体の画面と Web の画面で同じ表示名を使うため、表示名はここだけで決める。
"""

from __future__ import annotations

from typing import Literal

StatusCode = Literal[
    "booting",
    "ready",
    "locked",
    "alert",
    "error",
    "listening",
    "auth_listening",
    "transcribing",
    "authenticating",
    "thinking",
    "speaking",
    "followup",
]

STATUS_LABELS: dict[StatusCode, str] = {
    "booting": "起動中",
    "ready": "待機中",
    "locked": "ロック中",
    "alert": "警戒中",
    "error": "処理エラー",
    "listening": "録音中",
    "auth_listening": "本人確認録音中",
    "transcribing": "文字起こし中",
    "authenticating": "本人確認中",
    "thinking": "考え中",
    "speaking": "読み上げ中",
    "followup": "継続受付中",
}


def status_label(code: StatusCode) -> str:
    """状態の種類に対応する表示名を返す。"""
    return STATUS_LABELS[code]
