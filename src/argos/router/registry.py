"""ツール置き場（router.yaml）の読み込み・引数の検証・実行。

高速振り分け（argos.router.fast_router）と、エージェント向けの `argos-tool` コマンドの両方が
このモジュールを通してツールを動かす。引数の検証、実行するコマンド、ログを1か所にそろえるため。

ツールは、標準スキル・個人スキル（`~/.config/argos/skills`）のフォルダの `router.yaml` と、
個人ツールの置き場（`~/.config/argos/router-tools/*.yaml`）に書く。ファイルの更新時刻を見て読み直すので、ツールを足しても ARGOS の再起動は要らない。
"""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from argos.config.extensions import personal_router_tools_dir, personal_skills_dir
from argos.router.dynamic_choices import DynamicChoices
from argos.router.tool_parsing import load_file
from argos.router.tool_spec import (
    ToolError,
    ToolResult,
    ToolSpec,
    argos_root,
)

log = logging.getLogger(__name__)


def default_tool_dirs() -> tuple[Path, ...]:
    """ツール定義を探す既定の場所。標準スキル、個人スキル、個人ツールの順。

    同じ名前のツールは先に読んだ方を使い、後の方は誤りとして記録する。標準を先にするのは、
    個人の定義が知らないうちに標準のツールを置き換えないようにするため。置き換えたいときは
    config.yaml の extensions.overrides に名前を書く（ToolRegistry の overrides）。
    """
    return (argos_root() / "skills", personal_skills_dir(), personal_router_tools_dir())


def _trusted(path: Path) -> bool:
    """自分が持ち主で、他人が書き換えられないファイルだけを信頼する（コマンドを実行する設定のため）。"""
    try:
        info = path.stat()
    except OSError:
        return False
    if info.st_uid != os.getuid():
        log.warning("持ち主が違うため、ツール定義を読みません: %s", path)
        return False
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        log.warning("他人が書き換えられるため、ツール定義を読みません: %s", path)
        return False
    return True


def _definition_files(dirs: tuple[Path, ...]) -> list[Path]:
    """置き場からツール定義のファイルを集める。スキルは */router.yaml、追加の置き場は *.yaml。"""
    files: list[Path] = []
    for directory in dirs:
        if not directory.is_dir():
            continue
        files.extend(sorted(directory.glob("*/router.yaml")))
        files.extend(sorted(path for path in directory.glob("*.yaml") if path.name != "router.yaml"))
    return files


@dataclass
class _LoadedTools:
    """定義ファイルを順に読んで組み立てるツール一覧と、読み飛ばし・置き換えの記録。"""

    overrides: frozenset[str]
    tools: dict[str, ToolSpec] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    # 置き換えたツール名 → 置き換えられた（先に読んだ）定義ファイル
    replaced: dict[str, Path] = field(default_factory=dict)

    def add_file(self, path: Path) -> None:
        """定義ファイル1つを読み、ツールを足す。読めなければ誤りとして記録する。"""
        if not _trusted(path):
            self.errors[str(path)] = "持ち主または書き込み権限が安全でないため読みません"
            return
        try:
            specs = load_file(path)
        except ToolError as exc:
            self.errors[str(path)] = str(exc)
            log.warning("ツール定義を読み飛ばします: %s: %s", path, exc)
            return
        for spec in specs:
            self.add_spec(spec, path)

    def add_spec(self, spec: ToolSpec, path: Path) -> None:
        """ツールを1つ足す。同じ名前は、置き換えを許した名前で1回目のときだけ後の方を使う。"""
        existing = self.tools.get(spec.name)
        if existing is None:
            self.tools[spec.name] = spec
            return
        if spec.name in self.overrides and spec.name not in self.replaced:
            self.replaced[spec.name] = existing.source
            self.tools[spec.name] = spec
            log.info("ツール %s を %s の定義で置き換えます", spec.name, path)
            return
        self.errors[str(path)] = f"ツール名 {spec.name} が {existing.source} と重複しています"
        log.warning("ツール名が重複しています: %s (%s)", spec.name, path)

    def report_unused_overrides(self) -> None:
        """置き換えを許したのに置き換えなかった名前を、理由とともに記録する。"""
        for name in sorted(self.overrides - set(self.replaced)):
            reason = "置き換える個人のツールがないため、標準のまま使います" if name in self.tools else "その名前のツールがありません"
            self.errors[f"extensions.overrides の {name}"] = reason


class ToolRegistry:
    """ツール定義を置き場から読み、更新されたら読み直す。"""

    def __init__(
        self, dirs: tuple[Path, ...] | None = None, overrides: tuple[str, ...] = (), choices: DynamicChoices | None = None
    ) -> None:
        """探す場所・後から読んだ定義で置き換えてよいツール名・選択肢を取り出す役を受け取る。場所の省略時は既定の置き場。"""
        self._choices = choices if choices is not None else DynamicChoices(dict)
        self._dirs = tuple(dirs) if dirs is not None else default_tool_dirs()
        self._overrides = frozenset(overrides)
        self._lock = threading.Lock()
        self._stamp: tuple[tuple[str, float, int], ...] | None = None
        self._tools: dict[str, ToolSpec] = {}
        self.errors: dict[str, str] = {}
        self.replaced: dict[str, Path] = {}

    def _current_stamp(self, files: list[Path]) -> tuple[tuple[str, float, int], ...]:
        """ファイルの一覧と更新時刻・大きさ。変わったら読み直す。"""
        stamp = []
        for path in files:
            try:
                info = path.stat()
            except OSError:
                continue
            stamp.append((str(path), info.st_mtime, info.st_size))
        return tuple(stamp)

    def tools(self) -> dict[str, ToolSpec]:
        """いま使えるツールを、選択肢を入れて、名前で引ける辞書で返す。必要なら読み直す。"""
        return {name: self._choices.fill(spec) for name, spec in self._definitions().items()}

    def _definitions(self) -> dict[str, ToolSpec]:
        """定義に書かれたままのツールを返す。ファイルが変わっていたら読み直す。"""
        files = _definition_files(self._dirs)
        stamp = self._current_stamp(files)
        with self._lock:
            if stamp == self._stamp:
                return dict(self._tools)
            loaded = _LoadedTools(self._overrides)
            for path in files:
                loaded.add_file(path)
            loaded.report_unused_overrides()
            self._tools, self.errors, self.replaced, self._stamp = loaded.tools, loaded.errors, loaded.replaced, stamp
            log.info("ツール定義を読み込みました: %d個（読み飛ばし %d件）", len(loaded.tools), len(loaded.errors))
            return dict(loaded.tools)

    def get(self, name: str) -> ToolSpec:
        """名前でツールを返す。なければ ToolError。"""
        spec = self._definitions().get(name)
        if spec is None:
            raise ToolError(f"ツールがありません: {name}")
        return self._choices.fill(spec)

    def run(self, name: str, args: Mapping[str, object] | None = None, *, undo: bool = False) -> ToolResult:
        """ツールを検証して実行する。undo=True なら元に戻すコマンドを実行する。"""
        spec = self.get(name)
        values = spec.validate_args(args)
        command = spec.undo if undo else spec.command
        if not command:
            raise ToolError(f"{name} には元に戻すコマンドがありません")
        argv = spec.build_argv(values, command)
        env = {**os.environ, **dict(spec.env)}
        cwd = spec.working_directory(values)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=spec.timeout_seconds, check=False
            )
        except subprocess.TimeoutExpired:
            elapsed = (time.monotonic() - started) * 1000
            log.warning("ツールが時間内に終わりませんでした: %s (%.0fms)", name, elapsed)
            return ToolResult(name, False, "", None, elapsed_ms=elapsed, args=values)
        except OSError as exc:
            log.warning("ツールを起動できませんでした: %s: %s", name, exc)
            return ToolResult(name, False, "", None, stderr=str(exc), args=values)
        elapsed = (time.monotonic() - started) * 1000
        ok = proc.returncode == 0
        log.info("ツール実行: %s %s 結果=%s (%.0fms)", name, json.dumps(values, ensure_ascii=False),
                 "成功" if ok else f"失敗({proc.returncode})", elapsed)
        return ToolResult(
            name, ok, spec.format_reply(values, proc.stdout) if ok and not undo else "", proc.returncode,
            stdout=proc.stdout[-2000:], stderr=proc.stderr[-2000:], elapsed_ms=elapsed, args=values,
        )
