"""端末ターンで、エージェントの応答を別スレッドで読み、最初の応答を待つ間に進み具合の音声を挟む。"""

from __future__ import annotations

import hashlib
import queue
import threading
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Protocol, cast

from argos.config.groups import AgentProgressSettings
from argos.core.agent_progress import select_progress_wait_phrase
from argos.core.terminal_stream_turn import TurnEvent
from argos.services.agent.client import AgentClient

# ブラウザが URL で取りに来る進み具合の音声を、覚えておく数。古いものから捨てる。
PROGRESS_AUDIO_ASSET_LIMIT = 64
# 最初の応答を待つ間に、進み具合の音声を挟む間隔の下限（秒）。
MIN_PROGRESS_INTERVAL_SECONDS = 0.1

StreamItem = str | Exception | None


class RunnerDeliveryAcknowledger(Protocol):
    """Runnerジョブの配信完了を通知できるクライアント。"""

    def mark_delivered(self, job_id: str) -> None:
        """指定したRunnerジョブを配信済みにする。"""


@dataclass
class TerminalAgentStreamState:
    """別スレッドで読む端末応答と、配信確認待ちのRunnerジョブを保持する。"""

    events: queue.Queue[StreamItem]
    completed_job_id: str = ""

    def record_completion(self, job_id: str) -> None:
        """SSE送信後に配信確認するRunnerジョブIDを記録する。"""
        self.completed_job_id = job_id


class ProgressAudioStore:
    """進み具合の音声を、内容のハッシュで引けるように覚えておく。"""

    def __init__(self, limit: int | None = None) -> None:
        """覚えておく数の上限を受け取る。省くと既定の数にする。"""
        self._limit = PROGRESS_AUDIO_ASSET_LIMIT if limit is None else limit
        self._assets: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def add(self, wav_data: bytes) -> str:
        """音声を覚えて、その ID（内容のハッシュ）を返す。上限を超えたら古いものから捨てる。"""
        asset_id = hashlib.sha256(wav_data).hexdigest()
        with self._lock:
            self._assets[asset_id] = wav_data
            self._assets.move_to_end(asset_id)
            while len(self._assets) > self._limit:
                self._assets.popitem(last=False)
        return asset_id

    def get(self, asset_id: str) -> bytes | None:
        """覚えている音声を返し、最近使ったものとして並べ直す。無ければ None。"""
        with self._lock:
            wav_data = self._assets.get(asset_id)
            if wav_data is not None:
                self._assets.move_to_end(asset_id)
            return wav_data

    def __len__(self) -> int:
        """覚えている音声の数を返す。"""
        with self._lock:
            return len(self._assets)


def progress_event(text: str, asset_id: str) -> TurnEvent:
    """進み具合の音声を、URL で参照する SSE のイベントにする。"""
    return {"event": "progress", "text": text, "format": "wav", "url": f"/api/terminal/progress-audio/{asset_id}.wav"}


def ask_for_terminal(
    agent: AgentClient,
    prompt: str,
    slot: tuple[str, str],
    terminal_completion: Callable[[str], None] | None = None,
) -> Iterator[str]:
    """端末から頼んだことを示す応答先を付けて、エージェントの応答の差分を返す。

    slot は (name, provider)。空なら今のスロットで答える。
    terminal_completion は、Runner のジョブが終わったときにジョブIDを受け取る。
    """
    name, provider = slot
    with _terminal_response_target(agent, terminal_completion):
        if name and provider:
            yield from agent.ask_slot_stream(name, provider, prompt)
            return
        yield from agent.ask_stream(prompt)


def _terminal_response_target(
    agent: AgentClient, terminal_completion: Callable[[str], None] | None
) -> AbstractContextManager[object]:
    """応答先を端末にする文脈を返す。応答先を持たないエージェントでは何もしない。"""
    response_target = getattr(agent, "response_target", None)
    if not callable(response_target):
        return nullcontext()
    if terminal_completion is None:
        return cast(AbstractContextManager[object], response_target("terminal"))
    return cast(AbstractContextManager[object], response_target("terminal", terminal_completion))


def start_agent_stream(read: Callable[[Callable[[str], None]], Iterator[str]]) -> TerminalAgentStreamState:
    """最初の応答待ち中も進捗イベントを返せるよう、エージェントの読み取りを別スレッドで始める。

    read は、配信確認するジョブIDの受け手を受け取り、応答の差分を返す。
    """
    state = TerminalAgentStreamState(events=queue.Queue())

    def read_agent_stream() -> None:
        """エージェント差分または例外を順番どおりキューへ渡す。"""
        try:
            for delta in read(state.record_completion):
                state.events.put(delta)
        except Exception as exc:
            state.events.put(exc)
        finally:
            state.events.put(None)

    threading.Thread(target=read_agent_stream, name="terminal-agent-stream", daemon=True).start()
    return state


def wait_for_first_delta(
    state: TerminalAgentStreamState,
    progress: AgentProgressSettings,
    progress_for: Callable[[str], TurnEvent | None],
) -> Generator[TurnEvent, None, str | None]:
    """最初の応答差分まで待ち、長引く間は進み具合の音声のイベントを返す。

    progress_for は言い回しから音声のイベントを作る。返さないとき（None）は挟まない。
    """
    timeout_seconds = max(0.0, progress.first_delay_seconds)
    while True:
        try:
            item = state.events.get(timeout=timeout_seconds)
        except queue.Empty:
            event = progress_for(select_progress_wait_phrase(progress.wait_phrases))
            if event is not None:
                yield event
            timeout_seconds = max(MIN_PROGRESS_INTERVAL_SECONDS, progress.interval_seconds)
            continue
        if isinstance(item, Exception):
            raise item
        return item


def queued_deltas(state: TerminalAgentStreamState, first_delta: str | None) -> Iterator[str]:
    """先読み済みの最初の差分と後続キューを一つの応答ストリームに戻す。"""
    if first_delta is None:
        return
    yield first_delta
    while True:
        item = state.events.get()
        if isinstance(item, Exception):
            raise item
        if item is None:
            return
        yield item


def until(items: Iterator[str], should_stop: Callable[[], bool]) -> Iterator[str]:
    """should_stop が真になるまで items を渡す。止めた後の残りは items から続けて取り出せる。"""
    while not should_stop():
        try:
            yield next(items)
        except StopIteration:
            return
