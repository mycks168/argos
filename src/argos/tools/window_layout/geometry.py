"""ダッシュボードの中央ペイン・左右分割・Android の窓の矩形を、画面の大きさから求める純粋な計算。"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from argos.tools.window_layout.layout_settings import LayoutState

# 矩形は [x, y, 幅, 高さ]、大きさは [幅, 高さ]。保存ファイルとJSONの報告にそのまま書くのでリストで持つ。
Rect: TypeAlias = list[int]
Size: TypeAlias = list[int]
Track: TypeAlias = tuple[int, float]

DEFAULT_RATIO_PERCENT = 50


MIN_RATIO_PERCENT = 20


MAX_RATIO_PERCENT = 80


# この幅以下は、ダッシュボードが3分割の通常レイアウトではなくなる。
MIN_GRID_WIDTH = 760


# この幅を超えると、ダッシュボードは広い画面向けの列幅になる。
WIDE_GRID_WIDTH = 900


# ダッシュボード(dashboard.html)の.dashboardが使うgrid-template-columnsと同じ値。
# 画面幅ごとに (最小幅px, fr) の3列になる。CSSを変えたらここも合わせる。
GRID_WIDE: tuple[Track, Track, Track] = ((250, 0.82), (660, 2.0), (320, 1.0))


GRID_NARROW: tuple[Track, Track, Track] = ((178, 0.74), (345, 1.55), (235, 0.95))


GRID_GAP = 1


# 状態を示す枠(body::before/after)は、画面の端から5px内側に幅6pxで描かれる。
# 地図が上下いっぱいまで広がると枠の上下が隠れるため、その分だけ内側に収める。
FRAME_MARGIN = 12


def center_pane(width: int, height: int) -> Rect:
    """ダッシュボード中央ペインの位置と大きさを、画面幅からCSS gridと同じ計算で求める。

    上下は状態を示す枠を隠さないよう、FRAME_MARGINだけ内側に収める。

    minmax(最小幅, fr)の列は、fr按分で最小幅を下回る列を最小幅に固定して残りを再按分する。
    通常レイアウト（幅901px以上と761〜900px）だけが対象で、それより狭い表示は未対応。
    """
    if width <= MIN_GRID_WIDTH:
        raise ValueError("画面幅が狭く、3分割の通常レイアウトではありません")
    if height <= 2 * FRAME_MARGIN:
        raise ValueError("画面の高さが足りません")
    tracks = GRID_WIDE if width > WIDE_GRID_WIDTH else GRID_NARROW
    free = width - GRID_GAP * (len(tracks) - 1)
    if free < sum(minimum for minimum, _ in tracks):
        raise ValueError("画面幅が3列の最小幅の合計に足りません")
    fixed: dict[int, float] = {}
    while True:
        rest = free - sum(fixed.values())
        total = sum(fr for index, (_, fr) in enumerate(tracks) if index not in fixed)
        unit = rest / total
        low = [index for index, (minimum, fr) in enumerate(tracks) if index not in fixed and unit * fr < minimum]
        if not low:
            break
        fixed[low[0]] = tracks[low[0]][0]
    sizes = [fixed.get(index, unit * fr) for index, (_, fr) in enumerate(tracks)]
    left = sizes[0] + GRID_GAP
    return [round(left), FRAME_MARGIN, round(left + sizes[1]) - round(left), height - 2 * FRAME_MARGIN]


def fit_android(pane: Rect, size: Size | None) -> Rect:
    """ペインの中に、Androidの実サイズを中央寄せで収める矩形を返す。

    ペインより大きいサイズは指定しても窓が縮まずはみ出すため、矩形はペイン内に収めて要求する。
    サイズが不明ならペイン全体を使う。
    """
    x, y, w, h = pane
    if not size:
        return list(pane)
    width, height = min(size[0], w), min(size[1], h)
    return [x + (w - width) // 2, y + (h - height) // 2, width, height]


def parse_pane(value: str, width: int, height: int) -> Rect | None:
    """"x,y,w,h形式の矩形を検証して整数のリストで返す。autoならNone（画面幅から自動計算）。画面外の指定は拒否する。"""
    if str(value).strip() == "auto":
        return None
    try:
        x, y, w, h = (int(part) for part in str(value).split(","))
    except ValueError as exc:
        raise ValueError("--paneはx,y,w,hの整数4つで指定します") from exc
    if x < 0 or y < 0 or w < 1 or h < 1 or x + w > width or y + h > height:
        raise ValueError("--paneが画面の範囲外です")
    return [x, y, w, h]


def geometry(width: int, height: int, ratio: int, side: str, top: int = 0) -> tuple[Rect, Rect]:
    """指定比率から重なりのない左右の矩形を求める。topは上部でふさがっている高さ（パネルなど）。"""
    if not MIN_RATIO_PERCENT <= ratio <= MAX_RATIO_PERCENT or side not in ("left", "right"):
        raise ValueError("Androidの幅は20〜80%、位置はleftまたはrightです")
    if width < 2 or height - top < 1:
        raise ValueError("画面サイズが不正です")
    android = round(width * ratio / 100)
    usable = height - top
    if side == "left":
        return [0, top, android, usable], [android, top, width - android, usable]
    return [width - android, top, android, usable], [0, top, width - android, usable]


def plan_android(state: LayoutState, width: int, height: int, panel_height: int, size: Size | None) -> tuple[Rect | None, Size | None]:
    """モードごとの、Androidの窓の矩形と、その矩形に必要なAndroidの描画サイズを返す。

    Waydroidの窓はAndroidの描画サイズより小さくできないため、窓の大きさと描画サイズは揃える。
    ARGOSだけを出すモードはAndroidを使わないのでNone。
    """
    mode = state["mode"]
    if mode == "argos":
        return None, None
    if mode == "android":
        return [0, 0, width, height], [width, height]
    if mode == "pane":
        pane = state["pane"] or center_pane(width, height)
        return fit_android(pane, size), pane[2:]
    android = geometry(width, height, state["ratio"], state["side"], panel_height)[0]
    return android, android[2:]
