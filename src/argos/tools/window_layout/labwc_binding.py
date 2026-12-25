"""labwc の一時的な専用キーに、窓を並べる操作を割り当てる（rc.xml の組み立て）。"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass

from argos.tools.window_layout.geometry import Rect, geometry
from argos.tools.window_layout.layout_settings import LayoutState
from argos.tools.window_layout.waydroid import android_id

# 配置に使う専用キー。ほかの用途で使われていないことを確かめてから割り当てる。
LAYOUT_KEY = "W-C-A-F12"


# labwcのToggleAlwaysOnTop/Bottomは、ForEachで選んだ窓ではなく「フォーカス中の窓」に効く。
# そのため先にFocusで対象の窓へフォーカスを移す。また切り替えは現在の層から変わるだけで、
# 層の取得はできない。層は 通常・最前面・最背面 の3つで、次の並びなら現在の層によらず結果が決まる。
LAYER_TOP = ("Focus", "ToggleAlwaysOnBottom", "ToggleAlwaysOnBottom", "ToggleAlwaysOnTop")


LAYER_NORMAL = ("Focus", "ToggleAlwaysOnBottom", "ToggleAlwaysOnTop", "ToggleAlwaysOnTop")


ARGOS_QUERY = {"identifier": "*chrom*", "title": "ARGOS Dashboard"}


@dataclass(frozen=True)
class Screen:
    """窓を並べる画面の大きさと、上部でふさがっている高さ（パネルなど）。"""

    width: int
    height: int
    top: int = 0


@dataclass(frozen=True)
class Arrangement:
    """専用キーに割り当てる配置。stateのpaneには、Androidの窓を置く矩形を入れる。

    fullscreenは、いま全画面になっている窓（"android"・"argos"）。全画面の切り替えは反転なので、今の状態を知って打ち消す。
    """

    state: LayoutState
    package: str | None
    screen: Screen
    fullscreen: tuple[str, ...] = ()


class _KeybindWriter:
    """rc.xml と同じ名前空間で、専用キーの動作を書き足す。"""

    def __init__(self, root: ET.Element, package: str | None) -> None:
        """rc.xml の名前空間を調べ、書き出しで同じ名前空間が使われるよう登録する。"""
        self._ns = root.tag.partition("}")[0] + "}" if "}" in root.tag else ""
        if self._ns:
            ET.register_namespace("", self._ns[1:-1])
        self._package = package

    def add(self, parent: ET.Element, tag: str, **attrs: str) -> ET.Element:
        """同じ名前空間で要素を追加する。"""
        return ET.SubElement(parent, self._ns + tag, attrs)

    def actions(self, parent: ET.Element, *names: str) -> None:
        """引数のない動作を、並びの順に追加する。"""
        for name in names:
            self.add(parent, "action", name=name)

    def place(self, parent: ET.Element, rect: Rect) -> None:
        """窓を指定の矩形へ動かす。"""
        x, y, width, height = rect
        self.add(parent, "action", name="ResizeTo", width=str(width), height=str(height))
        self.add(parent, "action", name="MoveTo", x=str(x), y=str(y))

    def reset_binding(self, root: ET.Element) -> ET.Element:
        """専用キーの割り当てだけを作り直し、ほかのキーは残す。"""
        keyboard = root.find(self._ns + "keyboard")
        if keyboard is None:
            keyboard = self.add(root, "keyboard")
        for child in list(keyboard):
            if child.get("key") == LAYOUT_KEY:
                keyboard.remove(child)
        return self.add(keyboard, "keybind", key=LAYOUT_KEY)

    def for_each(self, binding: ET.Element, target: str) -> ET.Element:
        """対象の窓（"android"か"argos"）を選ぶForEachを追加し、窓ごとの動作を入れる要素を返す。"""
        action = self.add(binding, "action", name="ForEach")
        if target == "android":
            if self._package is None:
                raise RuntimeError("Androidアプリが未設定のため、Androidの窓を並べられません")
            self.add(action, "query", identifier=android_id(self._package))
        else:
            self.add(action, "query", **ARGOS_QUERY)
        return self.add(action, "then")


def build_binding(root: ET.Element, arrangement: Arrangement) -> ET.Element:
    """専用キーだけを置換し、他のlabwc設定を保持する。"""
    writer = _KeybindWriter(root, arrangement.package)
    binding = writer.reset_binding(root)
    if arrangement.state["mode"] == "pane":
        _add_pane_actions(writer, binding, arrangement)
        return root
    _add_split_actions(writer, binding, arrangement)
    if arrangement.state["mode"] != "split":
        target = "android" if arrangement.state["mode"] == "android" else "argos"
        writer.actions(writer.for_each(binding, target), "ToggleFullscreen", "Raise", "Focus")
    return root


def _add_pane_actions(writer: _KeybindWriter, binding: ET.Element, arrangement: Arrangement) -> None:
    """ARGOSを全画面にし、その上の指定範囲へAndroidを重ねる。重なり順は最後のRaiseで決まる。"""
    argos = writer.for_each(binding, "argos")
    if "argos" not in arrangement.fullscreen:
        writer.actions(argos, "ToggleFullscreen")
    writer.actions(argos, "Raise")
    android = writer.for_each(binding, "android")
    if "android" in arrangement.fullscreen:
        writer.actions(android, "ToggleFullscreen")
    # ARGOS側をタッチして前面に出ても、地図が隠れないよう最前面に固定する。
    writer.actions(android, *LAYER_TOP, "UnMaximize", "UnSnap")
    pane = arrangement.state["pane"]
    if pane is None:
        raise RuntimeError("Androidを重ねる範囲が決まっていません")
    writer.place(android, pane)
    writer.actions(android, "Raise")


def _add_split_actions(writer: _KeybindWriter, binding: ET.Element, arrangement: Arrangement) -> None:
    """AndroidとARGOSを左右に並べる。Androidアプリが未設定ならARGOSだけを動かす。"""
    state, screen = arrangement.state, arrangement.screen
    rectangles = geometry(screen.width, screen.height, state["ratio"], state["side"], screen.top)
    for target, rect in zip(("android", "argos"), rectangles, strict=True):
        if target == "android" and not arrangement.package:
            continue
        then = writer.for_each(binding, target)
        if target == "android":
            # paneモードで最前面にした場合に備え、通常の層へ戻す。
            writer.actions(then, *LAYER_NORMAL)
        if target in arrangement.fullscreen:
            writer.actions(then, "ToggleFullscreen")
        # windowRuleのSnapToEdgeで並んだウィンドウはタイル状態のため、解除しないと移動できない。
        writer.actions(then, "UnMaximize", "UnSnap")
        writer.place(then, rect)
