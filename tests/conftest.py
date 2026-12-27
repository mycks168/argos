"""テスト全体の共通設定。"""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_agent_definitions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """agy の音声用エージェントを、利用者のホームではなくテスト用のフォルダへ書き出させる。"""
    home = tmp_path / "home"
    monkeypatch.setattr("argos.services.agent.voice_hint.user_home", lambda: home)
    return home
