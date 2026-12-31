"""環境変数（config.yaml から変換したものを含む）から、会話スロットと利用枠のコマンドを読み込む。"""

from __future__ import annotations

import json
import os

from argos.config.agent_slot import AgentSlot, AgentUsageCommand
from argos.config.agent_slot_options import slot_execution_mode, slot_tmux_timeout
from argos.config.env_values import (
    optional_int,
)


def load_agent_slots(default_provider: str) -> tuple[AgentSlot, ...]:
    """環境変数からLLMエージェント会話スロットを読み込む。"""
    unified = os.environ.get("ARGOS_AGENT_SLOTS_JSON", "").strip()
    if unified:
        return _parse_unified_agent_slots(unified, default_provider)

    slots: list[AgentSlot] = []
    default_cwd = os.environ.get("ARGOS_AGENT_CWD", os.environ.get("ARGOS_CODEX_CWD", "/opt/argos"))
    index = 1
    while True:
        raw = os.environ.get(f"ARGOS_AGENT_SLOT_{index}", "")
        if not raw:
            break
        parts = [part.strip() for part in raw.split(",", 4)]
        if parts and parts[0]:
            slots.append(
                AgentSlot(
                    name=parts[0],
                    provider=parts[1] if len(parts) > 1 and parts[1] else default_provider,
                    cwd=parts[2] if len(parts) > 2 and parts[2] else default_cwd,
                    voicevox_speaker=optional_int(parts[3]) if len(parts) > 3 else None,
                    model=parts[4] if len(parts) > 4 else "",
                )
            )
        index += 1
    if slots:
        return tuple(slots)
    legacy_slots = _load_legacy_codex_slots(default_provider, default_cwd)
    if legacy_slots:
        return legacy_slots
    return (
        AgentSlot(
            name=os.environ.get("ARGOS_AGENT_SLOT_NAME", os.environ.get("ARGOS_CODEX_SLOT_NAME", "デフォルト")),
            provider=default_provider,
            cwd=default_cwd,
            voicevox_speaker=optional_int(os.environ.get("ARGOS_AGENT_SLOT_VOICEVOX_SPEAKER")),
        ),
    )


def _parse_unified_agent_slots(raw: str, default_provider: str) -> tuple[AgentSlot, ...]:
    """YAMLから変換されたローカル・リモート共通スロットを読み込む。"""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("agent.slotsはYAMLの配列で指定してください") from exc
    if not isinstance(payload, list) or not payload:
        raise ValueError("agent.slotsには1件以上のスロットが必要です")

    default_cwd = os.environ.get("ARGOS_AGENT_CWD", os.environ.get("ARGOS_CODEX_CWD", "/opt/argos"))
    slots: list[AgentSlot] = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("agent.slotsの各要素はテーブルで指定してください")
        slot_type = str(item.get("type", "local")).strip().lower()
        name = str(item.get("name", "")).strip()
        if not name or slot_type not in {"local", "remote"}:
            raise ValueError("agent.slotsにはnameと有効なtypeが必要です")
        if slot_type == "remote":
            remote_url = str(item.get("url", "")).strip().rstrip("/")
            remote_name = str(item.get("remote_name", "")).strip()
            remote_provider = str(item.get("remote_provider", "")).strip()
            if not all((remote_url, remote_name, remote_provider)):
                raise ValueError("リモートスロットにはurl、remote_name、remote_providerが必要です")
            slots.append(
                AgentSlot(
                    name=name,
                    provider="remote",
                    cwd=remote_url,
                    voicevox_speaker=optional_int(str(item.get("voicevox_speaker", ""))),
                    model=str(item.get("model", "")).strip(),
                    slot_type="remote",
                    remote_url=remote_url,
                    remote_token=str(item.get("token", "")).strip(),
                    remote_name=remote_name,
                    remote_provider=remote_provider,
                    ptt_cycle=bool(item.get("ptt_cycle", True)),
                    is_private=bool(item.get("is_private", False)),
                )
            )
            continue
        slots.append(
            AgentSlot(
                name=name,
                provider=str(item.get("provider", default_provider)).strip() or default_provider,
                cwd=str(item.get("cwd", default_cwd)).strip() or default_cwd,
                voicevox_speaker=optional_int(str(item.get("voicevox_speaker", ""))),
                model=str(item.get("model", "")).strip(),
                ptt_cycle=bool(item.get("ptt_cycle", True)),
                is_private=bool(item.get("is_private", False)),
                command=str(item.get("command", "")).strip(),
                extra_args=_slot_extra_args(item.get("extra_args", []), name),
                execution_mode=slot_execution_mode(item, name, default_provider),
                tmux_timeout_seconds=slot_tmux_timeout(item, name),
            )
        )
    if slots[0].is_private:
        raise ValueError("agent.slotsの先頭は起動時に選ばれるため、is_privateを指定できません")
    return tuple(slots)


def _slot_extra_args(value: object, slot_name: str) -> tuple[str, ...]:
    """YAMLスロットの追加引数を文字列配列として検証する。"""
    if value in (None, []):
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"agent.slots[{slot_name}].extra_argsは文字列の配列で指定してください")
    return tuple(item for item in value if item)


def _load_legacy_codex_slots(default_provider: str, default_cwd: str) -> tuple[AgentSlot, ...]:
    """旧ARGOS_CODEX_SLOT形式を互換のため読み込む。"""
    slots: list[AgentSlot] = []
    index = 1
    while True:
        raw = os.environ.get(f"ARGOS_CODEX_SLOT_{index}", "")
        if not raw:
            break
        parts = [part.strip() for part in raw.split(",", 3)]
        if parts and parts[0]:
            slots.append(
                AgentSlot(
                    name=parts[0],
                    provider=default_provider,
                    cwd=parts[1] if len(parts) > 1 and parts[1] else default_cwd,
                )
            )
        index += 1
    return tuple(slots)


def load_agent_usage_commands() -> tuple[AgentUsageCommand, ...]:
    """環境変数からエージェント別の利用枠取得コマンドを読み込む。"""
    commands: list[AgentUsageCommand] = []
    prefix = "ARGOS_AGENT_USAGE_COMMAND_"
    for name, value in sorted(os.environ.items()):
        if not name.startswith(prefix) or not value.strip():
            continue
        provider = name[len(prefix) :].strip().lower()
        if provider and provider not in {"timeout_seconds"}:
            commands.append(AgentUsageCommand(provider=provider, command=value.strip()))
    return tuple(commands)
