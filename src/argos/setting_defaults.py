"""設定を書かなかったときに使う、既定の言い回しと呼びかけの表記ゆれ。"""

from __future__ import annotations

# エージェント待機中に読み上げる進捗音声の既定フレーズ。
# provider共通。ARGOS_AGENT_PROGRESS_START_PHRASES などで上書きできる。
DEFAULT_AGENT_PROGRESS_START_PHRASES: tuple[str, ...] = (
    "わかった。少し待ってね。",
    "了解。やってみるね。",
    "確認するね。",
    "ちょっと待ってて。",
    "今見てみるね。",
    "すぐ調べるね。",
)


DEFAULT_AGENT_PROGRESS_WAIT_PHRASES: tuple[str, ...] = (
    "ちょっと時間かかってるけど、もう少し待ってね。",
    "もう少しだけ待ってね。まだ確認中だよ。",
    "まだ確認してる途中だよ。少し待ってね。",
    "時間かかってるけど、もうちょっと待ってね。",
)


# ウェイクワード経由STTの先頭に混ざる呼びかけの既定表記ゆれ。
# ARGOS_WAKEWORD_ALIASES（カンマ区切り）で上書きできる。
DEFAULT_WAKEWORD_ALIASES: tuple[str, ...] = (
    "アルゴス",
    "あるごす",
    "アルコス",
    "あるこす",
    "ARGOS",
    "Argos",
    "argos",
)


# 話している最中の相槌の文言。stt-gateway へ発話ごとに送り、ARGOS の起動時に合成しておく。
# VOICEVOX の 3 人の話者で聞き比べて決めた（2026-11-15）。「うんうん」は「う～ん」に、
# 「へえ」は上がって下がる抑揚が強く、「そうなんだ」は長くて抑揚が不自然に聞こえたため外した。
DEFAULT_STT_BACKCHANNEL_PHRASES = ("そっか", "なるほど", "うん")
