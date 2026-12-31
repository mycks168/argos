"""端末から届いた1ターンの入力と、それに答えるスロットの型。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from argos.config.agent_slot import runtime_slot_key
from argos.services.agent.console.protocol import ObservedTerminalInput

# stt-gateway が作った最初の返事を取り出す関数。まだ無ければ None を返す。
FirstReply = Callable[[], str | None]


@dataclass(frozen=True)
class TurnRequest:
    """端末から届いた1ターンの入力。

    入力は録音WAV(``wav_bytes``)またはテキスト(``text``)のどちらか一方。
    ``want_audio`` が False のときは応答テキストの差分だけを返す（母艦のスピーカーでは再生しない）。
    スロットを省くと今のスロットで答える。``first_reply`` は stt-gateway が作った最初の返事の取り出し方。
    """

    wav_bytes: bytes | None = None
    text: str | ObservedTerminalInput | None = None
    want_audio: bool = True
    slot_name: str = ""
    slot_provider: str = ""
    first_reply: FirstReply | None = None
    # 端末で「アルゴス」と呼ばれて始まった発話なら True。母艦の呼びかけと同じに確かめてから会話へ渡す。
    is_wakeword_call: bool = False
    # ARGOS への話しかけなら True（高速振り分けで片付けてよい）。相手のエージェントを選んで送った発話なら False。
    can_use_tools: bool = True
    # チャットなど、ARGOS の前にいない人からの相談なら True。本人確認の合言葉とみなさず、状態枠と画面の消灯にも触れない。
    is_relayed: bool = False


@dataclass(frozen=True)
class TurnTarget:
    """ターンを答えるスロット。is_explicit は、画面などからスロットを指定されたか。"""

    name: str
    provider: str
    is_explicit: bool

    @property
    def slot_key(self) -> str:
        """スロットキー。"""
        return runtime_slot_key(self.name, self.provider)

    @property
    def stream_slot(self) -> tuple[str, str]:
        """エージェントに渡すスロット。指定されていなければ今のスロットで答えるので空にする。"""
        return (self.name, self.provider) if self.is_explicit else ("", "")
