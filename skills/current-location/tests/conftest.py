"""current-location スキルのテスト設定。"""

from __future__ import annotations

import sys
from pathlib import Path

# スクリプトは単体で実行するファイルなので、テストからは scripts を import パスに足して読む。
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
