"""ツールの引数の選択肢を、設定ファイルかコマンドから取り出す。

スロット名のように端末ごとに違う値を、定義ファイルへ書き写さずに使うため。取り出した値だけを選択肢として受け付ける。
"""

from __future__ import annotations

import dataclasses
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property

from argos.router.tool_spec import ChoicesSource, ToolParam, ToolSpec

log = logging.getLogger(__name__)

COMMAND_TIMEOUT_SECONDS = 15.0
# 失敗したコマンドを、発話のたびに動かし続けないための間隔
RETRY_SECONDS = 60.0
# LLM に渡す長さと、索引を作る時間を抑えるための上限
MAX_CHOICES = 50
MAX_CHOICE_LENGTH = 40

CommandKey = tuple[str, tuple[str, ...]]


@dataclass(frozen=True)
class _Fetched:
    """コマンドから取り出した選択肢と、取り直す時刻（単調時計の秒）。"""

    choices: tuple[str, ...]
    expires_at_seconds: float


def _usable_choices(values: Iterable[object]) -> tuple[str, ...]:
    """選択肢に使える値だけを、重ならないように並べる。"""
    texts = (str(value).strip() for value in values if isinstance(value, (str, int)))
    usable = [text for text in dict.fromkeys(texts) if text.isprintable() and 0 < len(text) <= MAX_CHOICE_LENGTH]
    return tuple(usable[:MAX_CHOICES])


def _config_values(config: object, path: str) -> list[object]:
    """設定から、agent.slots[].name の形で指定された値をすべて集める。

    is_private を付けた要素は、画面や声に出さないものなので選択肢にしない。
    """
    found = [config]
    for segment in path.split("."):
        key = segment.removesuffix("[]")
        found = [item[key] for item in found if isinstance(item, Mapping) and key in item]
        if segment.endswith("[]"):
            found = [element for item in found if isinstance(item, list) for element in item]
            found = [item for item in found if not (isinstance(item, Mapping) and item.get("is_private"))]
    return found


class DynamicChoices:
    """choices_from を書いた引数に、取り出した選択肢を入れる。"""

    def __init__(self, read_config: Callable[[], Mapping[str, object]], *, runs_in_background: bool = False) -> None:
        """設定の読み方と、コマンドを裏で動かすかを受け取る。

        裏で動かすときは、発話を待たせないよう前に取り出した値を返し、まだなければ空にする。
        """
        self._read_config = read_config
        self._runs_in_background = runs_in_background
        self._lock = threading.Lock()
        self._fetched: dict[CommandKey, _Fetched] = {}
        self._workers: dict[CommandKey, threading.Thread] = {}

    @cached_property
    def _config(self) -> Mapping[str, object]:
        """設定の中身。本体は起動時の設定で動くので、途中で書き換えられても読み直さない。"""
        try:
            return self._read_config()
        except ValueError as exc:
            log.warning("選択肢を設定から取り出せません: %s", exc)
            return {}

    def fill(self, spec: ToolSpec) -> ToolSpec:
        """選択肢を取り出して入れたツールの定義を返す。取り出す引数がなければ、そのまま返す。"""
        if all(param.choices_from is None for param in spec.params):
            return spec
        return dataclasses.replace(spec, params=tuple(self._fill_param(spec, param) for param in spec.params))

    def _fill_param(self, spec: ToolSpec, param: ToolParam) -> ToolParam:
        """引数1つに選択肢を入れる。"""
        source = param.choices_from
        if source is None:
            return param
        if source.config:
            choices = _usable_choices(_config_values(self._config, source.config))
        else:
            choices = self._command_choices(spec, source)
        return dataclasses.replace(param, choices=choices)

    def _command_choices(self, spec: ToolSpec, source: ChoicesSource) -> tuple[str, ...]:
        """コマンドの選択肢を返す。古くなっていたら取り直す。"""
        key = (str(spec.source), source.command)
        with self._lock:
            fetched = self._fetched.get(key)
            is_fresh = fetched is not None and time.monotonic() < fetched.expires_at_seconds
            if not is_fresh and self._runs_in_background and key not in self._workers:
                worker = threading.Thread(target=self._fetch, args=(key, spec, source), name="router-choices", daemon=True)
                self._workers[key] = worker
                worker.start()
        if not is_fresh and not self._runs_in_background:
            self._fetch(key, spec, source)
            fetched = self._fetched.get(key)
        return fetched.choices if fetched is not None else ()

    def _fetch(self, key: CommandKey, spec: ToolSpec, source: ChoicesSource) -> None:
        """コマンドを動かして選択肢を覚える。失敗したら前の値を残し、少しあとで取り直す。"""
        choices = self._run(spec, source)
        with self._lock:
            previous = self._fetched.get(key)
            if choices is None:
                kept = previous.choices if previous is not None else ()
                self._fetched[key] = _Fetched(kept, time.monotonic() + RETRY_SECONDS)
            else:
                self._fetched[key] = _Fetched(choices, time.monotonic() + source.refresh_seconds)
            self._workers.pop(key, None)

    def _run(self, spec: ToolSpec, source: ChoicesSource) -> tuple[str, ...] | None:
        """コマンドの標準出力を、1行に1つの選択肢として読む。失敗したら None。"""
        argv = spec.build_argv({}, source.command)
        try:
            finished = subprocess.run(
                argv, cwd=spec.working_directory({}), env={**os.environ, **dict(spec.env)},
                capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS, check=True,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
            log.warning("選択肢のコマンドに失敗しました: %s (%s): %s", spec.name, spec.source, exc)
            return None
        return _usable_choices(finished.stdout.splitlines())

    def wait(self, timeout_seconds: float) -> None:
        """裏で動いているコマンドが終わるのを待つ。"""
        with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            worker.join(timeout_seconds)
