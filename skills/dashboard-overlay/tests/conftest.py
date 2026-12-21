"""dashboard-overlayスキルのテスト設定。"""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
# スクリプトどうしは同じフォルダのモジュールを import するので、テストからも同じ形で読めるようにする。
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
