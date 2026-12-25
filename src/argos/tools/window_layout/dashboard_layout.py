"""画面配置に合わせて、ダッシュボードのレイアウト（キオスク）と会話欄の位置を切り替える。"""

from __future__ import annotations

import json
import ssl
import subprocess
import urllib.request
from pathlib import Path

from argos.tools.window_layout.desktop import (
    user_unit_exists,
)
from argos.tools.window_layout.layout_settings import (
    DASHBOARD_LAYOUT_SETTING,
    DASHBOARD_LAYOUTS,
    SWAP_SETTING,
    setting,
)
from argos.value_types.json_types import JsonObject, JsonValue

# 表示方式ごとの、ダッシュボードのレイアウト。ここにないモード(argos・android)は今のまま変えない。
AUTO_DASHBOARD_LAYOUT: dict[str, str] = {"split": "sp", "pane": "standard"}


KIOSK_UNIT = "argos-dashboard-kiosk.service"


DEFAULT_DASHBOARD_PORT = "8765"


DASHBOARD_TIMEOUT_SECONDS = 10


KIOSK_RESTART_TIMEOUT_SECONDS = 60


# 設定で「切る」と書かれたときの値。
DISABLED_WORDS = ("false", "no", "0", "off")


ENABLED_WORDS = ("1", "true", "yes", "on")


def desired_dashboard_layout(mode: str) -> str | None:
    """モードに合わせてキオスクが開くダッシュボードのレイアウトを返す。変えないならNone。

    設定dashboard_layoutがstandard/sp/gridなら、モードによらずそれを使う。既定(auto)は、
    左右分割ならSP（狭い幅向け）、重ねる表示なら通常（中央ペインの計算が前提）にする。
    """
    fixed = setting(DASHBOARD_LAYOUT_SETTING).lower()
    if fixed and fixed != "auto":
        if fixed not in DASHBOARD_LAYOUTS:
            raise RuntimeError(f"dashboard_layoutはauto/standard/sp/gridで指定してください: {fixed}")
        return fixed
    return AUTO_DASHBOARD_LAYOUT.get(mode)


def apply_dashboard_layout(mode: str) -> bool:
    """必要ならキオスクのレイアウトを切り替える。キオスクを再起動したらTrueを返す。

    キオスクの起動スクリプトが読むファイルへレイアウトを書き、変わったときだけキオスクを
    再起動する（Chromiumの再読み込みで数秒かかる）。キオスクをこのユーザーが動かしていない
    端末では何もしない。
    """
    wanted = desired_dashboard_layout(mode)
    if not wanted or not user_unit_exists(KIOSK_UNIT):
        return False
    path = Path.home()/".local/state/argos/dashboard-layout"
    if path.exists() and path.read_text().strip() == wanted:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(wanted + "\n")
    temp.replace(path)
    subprocess.run(["systemctl", "--user", "restart", KIOSK_UNIT], check=True, timeout=KIOSK_RESTART_TIMEOUT_SECONDS)
    return True


def dashboard_call(path: str, payload: JsonObject | None = None) -> JsonValue:
    """ダッシュボードのAPIを呼ぶ。payloadがあればBearer認証付きのPOST、なければGETでJSONを返す。

    ダッシュボードのHTTPSが有効なら、自己署名の証明書を信頼して接続する。
    """
    port = setting("ARGOS_DASHBOARD_PORT") or DEFAULT_DASHBOARD_PORT
    secure = setting("ARGOS_DASHBOARD_SSL").lower() in ENABLED_WORDS
    url = f"{'https' if secure else 'http'}://127.0.0.1:{port}{path}"
    context = None
    if secure:
        certificate = Path(setting("ARGOS_DASHBOARD_SSL_CERT_PATH") or "~/.config/argos/tls/dashboard.crt").expanduser()
        if not certificate.is_file():
            raise RuntimeError(f"ダッシュボードTLS証明書が見つかりません: {certificate}")
        context = ssl.create_default_context(cafile=certificate)
    if payload is None:
        view_key = setting("ARGOS_DASHBOARD_VIEW_KEY")
        if view_key:
            url += ("&" if "?" in url else "?") + "key=" + view_key
        request = urllib.request.Request(url)
    else:
        token = setting("ARGOS_DASHBOARD_TOKEN")
        if not token:
            raise RuntimeError("ARGOS_DASHBOARD_TOKENが未設定です")
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
    with urllib.request.urlopen(request, timeout=DASHBOARD_TIMEOUT_SECONDS, context=context) as response:
        decoded: JsonValue = json.loads(response.read().decode())
        return decoded


def ensure_conversation_right() -> str:
    """中央ペインに会話欄があれば、中央と右を入れ替えて会話欄を右へ移す。結果の文字列を返す。

    中央ペインには地図が重なるため、会話欄が中央にあると隠れる。中央が会話欄以外
    （通知欄や重ねた表示）なら何もしない。ダッシュボードが応答しなくても配置は止めない。
    """
    if setting(SWAP_SETTING).lower() in DISABLED_WORDS:
        return "disabled"
    try:
        if center_top_type(dashboard_call("/api/state")) != "conversation":
            return "already"
        dashboard_call("/api/events", {"type": "swap_slots"})
    except (OSError, ValueError, RuntimeError) as exc:
        return f"skipped: {exc}"
    return "swapped"


def center_top_type(state: JsonValue) -> str:
    """ダッシュボードの状態から、中央ペインのいちばん上にある表示の種類を返す。形が違えばValueError。"""
    stacks = state.get("slot_stacks") if isinstance(state, dict) else None
    center = stacks.get("center") if isinstance(stacks, dict) else None
    top = center[-1] if isinstance(center, list) and center else None
    kind = top.get("type") if isinstance(top, dict) else None
    if not isinstance(kind, str):
        raise ValueError("ダッシュボードの状態に中央ペインの表示がありません")
    return kind
