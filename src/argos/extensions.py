"""利用者が自分で足す拡張（個人スキル・個人ツール）の置き場と、標準ツールの置き換えの設定。

個人の拡張はリポジトリの外（`~/.config/argos/` 以下）に置き、ARGOS を更新しても消えないようにする。
ツールの登録（argos.router.registry）、エージェントへの指示（argos.services.agent.client）、
`argos-tool` が同じ場所と同じ設定を見るよう、ここで1か所に決める。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

PERSONAL_SKILLS_DIR = "~/.config/argos/skills"
PERSONAL_ROUTER_TOOLS_DIR = "~/.config/argos/router-tools"
# config.yaml の extensions.overrides（配列）を、yaml_config がセミコロン区切りにしてこの名前で渡す。
TOOL_OVERRIDES_ENV = "ARGOS_EXTENSIONS_OVERRIDES"
TOOL_OVERRIDES_SEPARATOR = ";"


def personal_skills_dir() -> Path:
    """個人スキル（SKILL.md と router.yaml を持つフォルダ）の置き場を返す。"""
    return Path(PERSONAL_SKILLS_DIR).expanduser()


def personal_router_tools_dir() -> Path:
    """スキルを伴わない個人ツール定義（*.yaml）の置き場を返す。"""
    return Path(PERSONAL_ROUTER_TOOLS_DIR).expanduser()


def tool_overrides(environ: Mapping[str, str]) -> tuple[str, ...]:
    """個人のツールで置き換えてよい標準ツールの名前を、環境変数から読む。空の項目は捨てる。"""
    raw = environ.get(TOOL_OVERRIDES_ENV, "")
    return tuple(name.strip() for name in raw.split(TOOL_OVERRIDES_SEPARATOR) if name.strip())
