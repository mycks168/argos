"""音声の会話でエージェントへ伝える指示（短く話す・本題から話す）と、その渡し方。

指示はターンごとではなく、会話（セッション）ごとに1回渡す。
- 依頼の文に毎回付けると、会話の履歴が汚れ、コンテキストも使う。tmux の画面にもそのまま出る。
- Claude・Codex・Antigravity はどれも、指示を会話の始めに決め、続きの会話で付け替えても変わらない（2026-12-28 に実機で確認）。
  そのため、声のターンかどうかで付け外しはせず、どのターンにも同じ指示が効く。
- システム指示は、長い会話が要約されても残る。
"""

from __future__ import annotations

import json
from pathlib import Path

VOICE_SYSTEM_INSTRUCTION = (
    "ARGOS から届く依頼の回答は、音声で読み上げられることが多いです。要点だけを短く話し、細かい内容は画面に出してください。"
    "ARGOS が先に短い返事をしていることがあるので、回答は受け止めや相槌の言葉から始めず、本題から話してください。"
)

# Codex の -c に渡す設定。値は TOML として読まれるので、文字列として引用する（JSON の文字列は TOML の基本文字列と同じ書き方）。
CODEX_VOICE_CONFIG = f"developer_instructions={json.dumps(VOICE_SYSTEM_INSTRUCTION, ensure_ascii=False)}"

# Antigravity（agy）のカスタムエージェント。agy にはシステム指示を直接渡す引数がないため、
# 指示を書いたエージェントを ~/.gemini/config/agents/ に置き、--agent で選ぶ。
ANTIGRAVITY_VOICE_AGENT = "argos-voice"
# 使えるツールは必ず書く。省くと agy は読み取り中心の数個だけにし、コマンドもファイルの編集もできなくなる。
# 「全部」を表す書き方はなく、知らない名前があると起動に失敗する。
ANTIGRAVITY_VOICE_AGENT_TOOLS = (
    "read_file", "edit_file", "write_file", "run_command", "manage_task",
    "search_web", "generate_image", "schedule", "send_message",
)


def without_option(args: tuple[str, ...] | list[str], option: str) -> bool:
    """利用者が追加の引数で同じオプションを指定していないかを返す。指定していなければ True。"""
    return not any(arg == option or arg.startswith(f"{option}=") for arg in args)


def antigravity_agent_definition() -> str:
    """agy のカスタムエージェントの定義（YAML の前書きと、H1 から始まるシステム指示）を返す。"""
    return (
        "---\n"
        f"name: {ANTIGRAVITY_VOICE_AGENT}\n"
        "description: ARGOS の音声の会話用（ARGOS が書き出す。手で直さない）\n"
        "mainAgent: true\n"
        f"tools: [{', '.join(ANTIGRAVITY_VOICE_AGENT_TOOLS)}]\n"
        "---\n"
        "# システム指示\n"
        f"{VOICE_SYSTEM_INSTRUCTION}\n"
    )


def user_home() -> Path:
    """agy が設定を探す利用者のホームを返す。"""
    return Path.home()


def ensure_antigravity_voice_agent() -> str:
    """agy のカスタムエージェントを書き出し、--agent に渡す名前を返す。中身が同じなら書き直さない。"""
    path = user_home() / ".gemini" / "config" / "agents" / ANTIGRAVITY_VOICE_AGENT / "agent.md"
    definition = antigravity_agent_definition()
    try:
        if not path.exists() or path.read_text(encoding="utf-8") != definition:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(definition, encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Antigravity の音声用エージェントを書き出せません: {path}: {exc}") from exc
    return ANTIGRAVITY_VOICE_AGENT


def hermes_prompt(prompt: str) -> str:
    """指示を渡す引数がない Hermes へ、依頼の末尾に指示を付けて返す。"""
    return f"{prompt}\n\n（音声会話の補足：{VOICE_SYSTEM_INSTRUCTION}）"
