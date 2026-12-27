"""agy の stream-json 常駐プロセスで Antigravity と対話するクライアント。

`agy --input-format stream-json --output-format stream-json --print=` を
スロットごとに1つ起動したまま保持し、標準入力へ1行ずつ NDJSON を送って
1ターンずつ応答を受け取る。Runner はジョブごとにクライアントを作り直すため、
プロセスはモジュール単位のレジストリで保持して使い回す。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import IO, Protocol

from argos.config.agent_slot import AgentSlot
from argos.config.settings import (
    Settings,
    resolve_agent_slot_command,
    resolve_agent_slot_extra_args,
    resolve_agent_slot_model,
)
from argos.services.agent.providers.antigravity.cli import (
    AntigravitySessionStore,
)
from argos.services.agent.session_store import slot_key
from argos.services.agent.voice_hint import (
    ensure_antigravity_voice_agent,
    without_option,
)

log = logging.getLogger(__name__)

STREAM_ERROR_LOG_PATH = Path("/tmp/argos/antigravity-stream-error.log")
# 起動直後の init イベントを待つ上限秒数
INIT_TIMEOUT_SECONDS = 60.0
# 標準出力が閉じたことを表す番兵
_EOF = object()

class AgyTurnFailedError(RuntimeError):
    """agy が result でターンの失敗を返したときに送出する例外。"""


class StartAgy(Protocol):
    """agy を作業フォルダで起動し、標準入出力をつないだプロセスを返す関数の形。"""

    def __call__(self, command: list[str], cwd: str) -> subprocess.Popen[str]:
        """プロセスを起動して返す。"""


def start_agy(command: list[str], cwd: str) -> subprocess.Popen[str]:
    """agy を stream-json で1行ずつやり取りできるように起動する。"""
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        env=os.environ.copy(),
        bufsize=1,
    )


def parse_go_duration(value: str) -> float:
    """Go 形式の時間文字列（例: 10m0s, 1h, 90s）を秒へ変換する。0や空は無期限として0を返す。"""
    text = value.strip()
    if not text:
        return 0.0
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        raise ValueError(f"時間の形式が不正です: {value}")
    scale = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(number) * scale[unit] for number, unit in parts)


class AgyStreamProcess:
    """stream-json モードで常駐する agy プロセス1つを管理する。"""

    def __init__(self, command: list[str], cwd: str, start: StartAgy = start_agy) -> None:
        """プロセスを起動し、標準出力・標準エラーの読み取りスレッドを開始する。"""
        self.command = command
        self.conversation_id = ""
        self.turn_lock = threading.Lock()
        self._events: queue.Queue[object] = queue.Queue()
        self._proc = start(command, cwd)
        threading.Thread(target=self._read_stdout, daemon=True, name="agy-stream-stdout").start()
        threading.Thread(target=self._drain_stderr, daemon=True, name="agy-stream-stderr").start()

    def alive(self) -> bool:
        """プロセスが動いているかを返す。"""
        return self._proc.poll() is None

    def wait_init(self, timeout: float = INIT_TIMEOUT_SECONDS) -> str:
        """init イベントを待って会話IDを記録し、返す。"""
        event = self.next_event(timeout)
        if not isinstance(event, dict) or event.get("event") != "init":
            raise RuntimeError(f"agy stream の起動に失敗しました: {_describe(event)}")
        raw_id = event.get("conversation_id", "")
        self.conversation_id = raw_id if isinstance(raw_id, str) else ""
        return self.conversation_id

    def send(self, prompt: str) -> None:
        """ユーザー発話を1行の NDJSON として標準入力へ書き込む。"""
        stdin = self._proc.stdin
        if stdin is None or not self.alive():
            raise RuntimeError("agy stream プロセスが終了しています")
        message = {"event": "user", "message": {"role": "user", "content": prompt}}
        stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        stdin.flush()

    def next_event(self, timeout: float | None) -> object:
        """次のイベントを返す。時間切れは TimeoutError、出力終了は _EOF を返す。"""
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("agy stream の応答が時間内に届きませんでした") from exc

    def stop(self) -> None:
        """プロセスを終了させる。応答しなければ強制終了する。"""
        if not self.alive():
            return
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except OSError:
            pass
        self._proc.terminate()
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()

    def _read_stdout(self) -> None:
        """標準出力を1行ずつ JSON として解釈し、キューへ積む。"""
        stdout: IO[str] | None = self._proc.stdout
        if stdout is not None:
            for line in stdout:
                text = line.strip()
                if not text:
                    continue
                try:
                    self._events.put(json.loads(text))
                except json.JSONDecodeError:
                    log.warning("agy stream の解釈できない出力: %s", text[:200])
        self._events.put(_EOF)

    def _drain_stderr(self) -> None:
        """標準エラーを読み捨てずにログへ残し、パイプ詰まりを防ぐ。"""
        stderr: IO[str] | None = self._proc.stderr
        if stderr is None:
            return
        for line in stderr:
            _append_log(STREAM_ERROR_LOG_PATH, line)


class _ProcessRegistry:
    """スロットキーごとの常駐プロセスを保持する。"""

    def __init__(self) -> None:
        """空のレジストリを作る。"""
        self._lock = threading.Lock()
        self._processes: dict[str, AgyStreamProcess] = {}

    def get(self, key: str) -> AgyStreamProcess | None:
        """生存中のプロセスを返す。死んでいれば破棄して None を返す。"""
        with self._lock:
            process = self._processes.get(key)
            if process is not None and not process.alive():
                del self._processes[key]
                return None
            return process

    def put(self, key: str, process: AgyStreamProcess) -> None:
        """プロセスを登録する。"""
        with self._lock:
            self._processes[key] = process

    def discard(self, key: str) -> None:
        """プロセスを停止して登録から外す。"""
        with self._lock:
            process = self._processes.pop(key, None)
        if process is not None:
            process.stop()

    def stop_all(self) -> None:
        """全プロセスを停止する。"""
        with self._lock:
            processes = list(self._processes.values())
            self._processes.clear()
        for process in processes:
            process.stop()


REGISTRY = _ProcessRegistry()
atexit.register(REGISTRY.stop_all)


class AntigravityStreamClient:
    """常駐 agy プロセスへ stream-json で発話を送るクライアント。"""

    def __init__(
        self,
        settings: Settings,
        slot: AgentSlot,
        registry: _ProcessRegistry = REGISTRY,
        start: StartAgy = start_agy,
    ) -> None:
        """スロット設定と保存済み会話IDを読み込む。"""
        if slot.provider.strip().lower() != "antigravity":
            raise ValueError(f"stream方式はantigravityのみ対応しています: {slot.name}")
        self._settings = settings
        self._slot = slot
        self._registry = registry
        self._start = start
        self._key = slot_key(slot)
        self._store = AntigravitySessionStore(Path(settings.agent.state_path).expanduser())
        self._turn_timeout = parse_go_duration(settings.antigravity.print_timeout)

    @property
    def current_name(self) -> str:
        """スロット名を返す。"""
        return self._slot.name

    @property
    def current_provider(self) -> str:
        """provider 名を返す。"""
        return self._slot.provider

    @property
    def current_model(self) -> str:
        """スロットで指定するモデルを返す。"""
        return resolve_agent_slot_model(self._settings, self._slot)

    def next_slot(self) -> str:
        """1スロット専用のため、切り替えずに名前を返す。"""
        return self.current_name

    def ask(self, prompt: str) -> str:
        """発話を送り、最終応答を返す。"""
        return "".join(self.ask_stream(prompt))

    def ask_stream(self, prompt: str) -> Generator[str, None, None]:
        """発話を送り、応答の本文差分を届いた順に返す。"""
        process = self._ensure_process()
        with process.turn_lock:
            completed = False
            try:
                process.send(f"{self._settings.antigravity.prompt_prefix}{prompt}")
                yield from self._read_turn(process)
                completed = True
            except AgyTurnFailedError:
                # ターンは result まで読み終えているので、プロセスは次のターンにも使える
                completed = True
                raise
            finally:
                if not completed:
                    # 読み残しのイベントが次のターンへ混ざらないよう、プロセスごと捨てる
                    self._registry.discard(self._key)

    def reset_current(self) -> None:
        """常駐プロセスを止め、保存済み会話IDを消して新規会話にする。"""
        self._registry.discard(self._key)
        self._store.clear(self._key)

    def _ensure_process(self) -> AgyStreamProcess:
        """生存中のプロセスを返す。なければ保存済み会話を再開して起動する。"""
        process = self._registry.get(self._key)
        if process is not None:
            return process
        conversation_id = self._store.load(self._key)
        command = self.build_command(conversation_id)
        log.info("agy stream 起動: slot=%s cwd=%s command=%s", self._slot.name, self._slot.cwd, command)
        process = AgyStreamProcess(command, self._slot.cwd, self._start)
        try:
            new_id = process.wait_init()
        except Exception:
            process.stop()
            raise
        if new_id and new_id != conversation_id:
            self._store.save(self._key, new_id)
        self._registry.put(self._key, process)
        return process

    def build_command(self, conversation_id: str) -> list[str]:
        """常駐起動用のコマンドラインを組み立てる。"""
        command = [resolve_agent_slot_command(self._settings, self._slot)]
        if self._settings.antigravity.skip_permissions:
            command.append("--dangerously-skip-permissions")
        if self._settings.antigravity.sandbox:
            command.append("--sandbox")
        model = resolve_agent_slot_model(self._settings, self._slot)
        if model:
            command.extend(["--model", model])
        if conversation_id:
            command.extend(["--conversation", conversation_id])
        extra_args = _strip_io_args(resolve_agent_slot_extra_args(self._settings, self._slot))
        if without_option(extra_args, "--agent"):
            command.extend(["--agent", ensure_antigravity_voice_agent()])
        command.extend(extra_args)
        command.extend(["--input-format", "stream-json", "--output-format", "stream-json", "--print="])
        return command

    def _read_turn(self, process: AgyStreamProcess) -> Generator[str, None, None]:
        """result イベントまで読み、agent_response の本文差分を返す。

        result が失敗を表していれば AgyTurnFailedError を送出する。
        """
        deadline = time.monotonic() + self._turn_timeout if self._turn_timeout > 0 else None
        while True:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                event = process.next_event(remaining)
            except TimeoutError:
                self._registry.discard(self._key)
                raise
            if event is _EOF:
                self._registry.discard(self._key)
                raise RuntimeError("agy stream プロセスが応答の途中で終了しました")
            if not isinstance(event, dict):
                continue
            kind = event.get("event")
            if kind == "step_update":
                delta = _agent_delta(event.get("step_update"))
                if delta:
                    yield delta
            elif kind == "result":
                error = _result_error(event.get("result"))
                if error:
                    raise AgyTurnFailedError(error)
                return


# 常駐方式が自前で指定するため、extra_args から外す入出力系の引数
_IO_FLAGS = ("--input-format", "--output-format", "--print", "--prompt", "-p")


def _strip_io_args(args: tuple[str, ...]) -> list[str]:
    """extra_args から入出力形式・プロンプト指定を、値の引数ごと取り除く。"""
    result: list[str] = []
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _IO_FLAGS:
            skip_next = True
            continue
        if any(arg.startswith(f"{flag}=") for flag in _IO_FLAGS):
            continue
        result.append(arg)
    return result


def _agent_delta(update: object) -> str:
    """step_update から利用者向け本文の差分だけを取り出す。"""
    if not isinstance(update, dict) or update.get("step_type") != "agent_response":
        return ""
    delta = update.get("text_delta", "")
    return delta if isinstance(delta, str) else ""


def _result_error(result: object) -> str:
    """result が失敗を表していればエラー文を、成功なら空文字を返す。"""
    if not isinstance(result, dict):
        return "agy stream の結果を解釈できませんでした"
    if result.get("status") != "SUCCESS":
        return f"agy stream エラー: {result.get('error') or result.get('status')}"
    return ""


def _describe(event: object) -> str:
    """ログ・例外用にイベントを短く文字列化する。"""
    if event is _EOF:
        return "プロセスが終了しました（ログインや引数を確認してください）"
    return str(event)[:300]


def _append_log(path: Path, text: str) -> None:
    """デバッグログへ追記する。書けなくても本処理は止めない。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        pass
