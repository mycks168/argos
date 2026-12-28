"""端末で「アルゴス」と呼ばれて始まった発話を、同じ呼びかけを母艦が受け取っていれば母艦に譲る。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace

from argos.core.mothership_calls import MothershipCalls
from argos.core.status_controller import StatusController
from argos.core.terminal_stream_turn import TerminalStreamPorts

log = logging.getLogger(__name__)


class CalledTurn:
    """呼びかけで始まった端末の発話1回。端末が答えると決まるまで、母艦の状態と声の出力先を変えない。

    先に「録音中」へ変えると、母艦が同じ呼びかけを受け付けなくなるため。
    """

    def __init__(
        self,
        calls: MothershipCalls,
        status: StatusController,
        accept_text: Callable[[str], str | None],
        on_accepted: Callable[[], None],
    ) -> None:
        """母艦の呼びかけの記録・母艦の状態と、呼びかけの確かめ方・端末が答えると決まったときに呼ぶ処理を受け取る。"""
        self._calls = calls
        self._status = status
        self._accept_text = accept_text
        self._on_accepted = on_accepted
        self._started_at = calls.now()
        self._token: int | None = None

    def ports(self, ports: TerminalStreamPorts) -> TerminalStreamPorts:
        """PTT の発話の機能のうち、母艦に譲るまでの動きが違うものを差し替える。"""

        def backchannel_audio(text: str) -> bytes | None:
            """母艦も同じ発話を聞いている間は、相槌を母艦に任せる。"""
            return None if self._calls.overlaps(self._started_at) else ports.backchannel_audio(text)

        return replace(
            ports,
            backchannel_audio=backchannel_audio,
            # 録音中・文字起こし中は、どちらが答えるか決まっていないため、母艦の状態に出さない。
            show_status=lambda _code: None,
            finish_status=self._finish_status,
            is_superseded=self._is_superseded,
            accept_text=self._accepted_text,
        )

    def _is_superseded(self) -> bool:
        """母艦に譲るならTrueを返す。譲らなければ、ここから端末の発話として扱う。"""
        if self._calls.supersedes(self._started_at):
            log.info("同じ呼びかけを母艦が受け取ったため、端末の発話を母艦に譲ります")
            return True
        self._token = self._status.current_generation()
        return False

    def _accepted_text(self, transcript: str) -> str | None:
        """呼びかけの確かめを通ったら、ここから端末の発話として扱い、会話へ渡す本文を返す。"""
        text = self._accept_text(transcript)
        if text is not None:
            self._on_accepted()
        return text

    def _finish_status(self) -> None:
        """端末が答えたときだけ、母艦の状態を元に戻す。"""
        if self._token is not None:
            self._status.finish(self._token)
