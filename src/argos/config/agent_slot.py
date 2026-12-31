"""LLMエージェントの会話スロットと、利用枠を取るコマンドの設定値。"""

from __future__ import annotations

from dataclasses import dataclass


def runtime_slot_key(name: str, provider: str) -> str:
    """動いている間にスロットを見分けるキーを作る（保存には使わない）。

    名前と provider の組で1つのスロットを指す。NUL で区切るのは、どちらの値にも現れないため。
    """
    return f"{provider}\0{name}"


@dataclass(frozen=True)
class AgentSlot:
    """LLMエージェントの会話スロット設定。"""

    name: str
    provider: str
    cwd: str
    voicevox_speaker: int | None = None
    model: str = ""
    slot_type: str = "local"
    remote_url: str = ""
    remote_token: str = ""
    remote_name: str = ""
    remote_provider: str = ""
    ptt_cycle: bool = True
    command: str = ""
    extra_args: tuple[str, ...] = ()
    execution_mode: str = "cli"
    tmux_timeout_seconds: float = 1800.0
    # 画面・声・応答完了の知らせに出さない。チャットなど、別の窓口だけから使うスロットに付ける。
    is_private: bool = False


@dataclass(frozen=True)
class AgentUsageCommand:
    """LLMエージェント利用枠を取得する外部コマンド設定。"""

    provider: str
    command: str
