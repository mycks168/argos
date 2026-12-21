"""利用者が自分で足す拡張（個人スキル・個人ツール）の置き場。

個人の拡張はリポジトリの外（`~/.config/argos/` 以下）に置き、ARGOS を更新しても消えないようにする。
ツールの登録（argos.router.registry）とエージェントへの指示（argos.services.agent.client）が
同じ場所を見るよう、ここで1か所に決める。
"""

from __future__ import annotations

from pathlib import Path

PERSONAL_SKILLS_DIR = "~/.config/argos/skills"
PERSONAL_ROUTER_TOOLS_DIR = "~/.config/argos/router-tools"


def personal_skills_dir() -> Path:
    """個人スキル（SKILL.md と router.yaml を持つフォルダ）の置き場を返す。"""
    return Path(PERSONAL_SKILLS_DIR).expanduser()


def personal_router_tools_dir() -> Path:
    """スキルを伴わない個人ツール定義（*.yaml）の置き場を返す。"""
    return Path(PERSONAL_ROUTER_TOOLS_DIR).expanduser()
