"""個人拡張の置き場のテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

from argos.config.extensions import (
    personal_router_tools_dir,
    personal_skills_dir,
    tool_overrides,
)


def test_personal_dirs_are_under_home_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """個人スキルと個人ツールは、どちらもホームの ~/.config/argos 以下に置く。"""
    monkeypatch.setenv("HOME", str(tmp_path))

    assert personal_skills_dir() == tmp_path / ".config/argos/skills"
    assert personal_router_tools_dir() == tmp_path / ".config/argos/router-tools"


def test_tool_overrides_reads_semicolon_separated_names() -> None:
    """置き換えてよいツール名はセミコロン区切りで読み、空白と空の項目を捨てる。"""
    assert tool_overrides({"ARGOS_EXTENSIONS_OVERRIDES": " car_navigate ; ;rain_radar"}) == ("car_navigate", "rain_radar")
    assert tool_overrides({}) == ()
