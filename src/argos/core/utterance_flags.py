"""PTT とウェイクワードの録音が、互いの状態を知るための印。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass(frozen=True)
class UtteranceFlags:
    """ウェイクワードの録音まわりの印。PTT とウェイクワードの両方から読み書きする。"""

    # ウェイクワードの後の発話を録っている間。
    wakeword_recording: threading.Event = field(default_factory=threading.Event)
    # ウェイクワードの録音中に PTT が押され、離すまで録音を続ける間。
    ptt_hold: threading.Event = field(default_factory=threading.Event)
    # 呼びかけを文字起こしで確かめるまでの間。誤検知で相槌を鳴らさないよう、この間は鳴らさない。
    awaiting_verification: threading.Event = field(default_factory=threading.Event)
    # ウェイクワードの録音中にPTTが押されたか。押したなら話す意思がはっきりしているので確かめない。
    confirmed_by_ptt: threading.Event = field(default_factory=threading.Event)

    def clear_wakeword(self) -> None:
        """ウェイクワードの録音が終わったときに、録音中・継続・確かめ待ちの印を下ろす。"""
        self.wakeword_recording.clear()
        self.ptt_hold.clear()
        self.awaiting_verification.clear()
