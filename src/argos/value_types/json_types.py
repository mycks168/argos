"""JSON として読み書きする値の型。

送り手や保存先ごとに中身が決まっていない JSON を、`Any` を使わずに表すために使う。
"""

from __future__ import annotations

from typing import TypeAlias

JsonValue: TypeAlias = "str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]"
JsonObject: TypeAlias = "dict[str, JsonValue]"
