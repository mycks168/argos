"""トップの画面で出すレイアウトの選び方（純粋な関数）。"""

from __future__ import annotations

from argos.services.dashboard.server_config import normalize_layout

# URLの?layout=で指定できるレイアウト名。
LAYOUT_CHOICES = ("standard", "sp", "grid")


def choose_layout(
    *,
    cookie_layout: str | None,
    default_layout: str,
    startup_layout: str,
    requested_layout: str,
    is_opening_settings: bool,
) -> str:
    """トップの画面のレイアウトを選ぶ。

    前回の手動選択（Cookie。なければ None）、なければ既定値を使う。自動配置の記録（startup_layout）は初回の候補にとどめ、
    Cookie を上書きしない。キオスクなどが ?layout= で指定したものは何より優先する。
    設定画面を開くときは、グリッドでは開けないので標準にする。
    """
    remembered = normalize_layout(cookie_layout) if cookie_layout is not None else ""
    layout = remembered or default_layout
    if not remembered and startup_layout in LAYOUT_CHOICES:
        layout = startup_layout
    if requested_layout in LAYOUT_CHOICES:
        layout = requested_layout
    if is_opening_settings and layout == "grid":
        return "standard"
    return layout
