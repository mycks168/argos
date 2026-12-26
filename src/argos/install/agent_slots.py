"""対話での設定のうち、使うエージェントと会話スロットの質問と、config.yaml のスロットの形との行き来。"""

from __future__ import annotations

import json
from typing import Callable

from argos.install.prompts import unique
from argos.value_types.json_types import JsonObject, JsonValue

AGENT_PROVIDER_CHOICES = ("codex", "antigravity", "claude", "hermes")


AGENT_SLOT_NAME_DEFAULTS = {
    "codex": "Codex",
    "antigravity": "Antigravity",
    "claude": "Claude",
    "hermes": "Hermes",
}


AGENT_SLOT_VOICE_DEFAULTS = {
    "codex": "2",
    "antigravity": "51",
    "claude": "8",
    "hermes": "2",
}


def prepare_unified_slots_for_configure(values: dict[str, str]) -> list[JsonObject] | None:
    """統合スロットのローカル部分を既存の対話設定形式へ展開する。"""
    raw = values.pop("ARGOS_AGENT_SLOTS_JSON", "").strip()
    if not raw:
        return None
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError("agent.slotsはYAMLの配列で指定してください")
    template: list[JsonObject] = [item for item in payload if isinstance(item, dict)]
    local_slots = [item for item in template if str(item.get("type", "local")).lower() != "remote"]
    for index, item in enumerate(local_slots, start=1):
        values[f"ARGOS_AGENT_SLOT_{index}"] = ",".join(
            (
                str(item.get("name", "")),
                str(item.get("provider", "")),
                str(item.get("cwd", "")),
                str(item.get("voicevox_speaker", "")),
                str(item.get("model", "")),
            )
        )
    return template


def restore_unified_slots_after_configure(
    values: dict[str, str],
    template: list[JsonObject] | None,
) -> None:
    """対話更新したローカルスロットを元のリモート配置へ戻す。"""
    if template is None:
        return
    configured: list[JsonObject] = [
        {
            "type": "local",
            "name": item["name"],
            "provider": item["provider"],
            "cwd": item["cwd"],
            **({"voicevox_speaker": int(item["voice"])} if item.get("voice") else {}),
            **({"model": item["model"]} if item.get("model") else {}),
        }
        for item in read_agent_slot_values(values)
    ]
    merged: list[JsonValue] = []
    local_index = 0
    for item in template:
        if str(item.get("type", "local")).lower() == "remote":
            merged.append(item)
        elif local_index < len(configured):
            merged.append(configured[local_index])
            local_index += 1
    merged.extend(configured[local_index:])
    values["ARGOS_AGENT_SLOTS_JSON"] = json.dumps(merged, ensure_ascii=False)
    for index in agent_slot_indices(values):
        values.pop(f"ARGOS_AGENT_SLOT_{index}", None)


MODEL_NONE_WORDS = frozenset({"-", "none", "null", "なし", "不要", "既定", "デフォルト"})
VOICE_NONE_WORDS = frozenset({"-", "none", "null", "なし", "不要"})
DEFAULT_AGENT_CWD = "/home/argos"


def ask_agent_slots(
    values: dict[str, str],
    *,
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> None:
    """利用するエージェントと会話スロットを対話入力で更新する。"""
    providers = ask_providers(values, input_func=input_func, output_func=output_func)
    if not providers:
        return
    existing_slots = read_agent_slot_values(values)
    values["ARGOS_AGENT_PROVIDER"] = providers[0]
    output_func("選択したproviderごとに会話スロットを作成します。")
    for index, provider in enumerate(providers, 1):
        existing = first_slot_for_provider(existing_slots, provider)
        values[f"ARGOS_AGENT_SLOT_{index}"] = ask_one_slot(values, provider, existing, input_func)
    max_existing = max([len(existing_slots), len(providers)] + agent_slot_indices(values))
    for index in range(len(providers) + 1, max_existing + 1):
        values[f"ARGOS_AGENT_SLOT_{index}"] = ""


def ask_providers(
    values: dict[str, str],
    *,
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> list[str]:
    """使うproviderを尋ね、変更しないときは空の一覧を返す。"""
    current = ",".join(current_agent_providers(values)) or values.get("ARGOS_AGENT_PROVIDER", "codex")
    output_func(f"利用可能なエージェント: {', '.join(AGENT_PROVIDER_CHOICES)}")
    answer = input_func(f"使うエージェントprovider。複数はカンマ区切り [{current}]: ").strip()
    if not answer:
        return []
    providers = parse_agent_provider_list(answer)
    invalid = [provider for provider in providers if provider not in AGENT_PROVIDER_CHOICES]
    if invalid:
        output_func(f"未対応のproviderです: {', '.join(invalid)}。スロット設定は変更しません。")
        return []
    if not providers:
        output_func("providerが指定されなかったため、スロット設定は変更しません。")
    return providers


def ask_one_slot(
    values: dict[str, str],
    provider: str,
    existing: dict[str, str],
    input_func: Callable[[str], str],
) -> str:
    """1つのproviderのスロットを尋ね、ARGOS_AGENT_SLOT_N の値を返す。"""
    default_cwd = values.get("ARGOS_AGENT_CWD") or values.get("ARGOS_CODEX_CWD") or DEFAULT_AGENT_CWD
    default_name = existing.get("name") or AGENT_SLOT_NAME_DEFAULTS.get(provider, provider)
    default_slot_cwd = existing.get("cwd") or default_cwd
    default_voice = existing.get("voice") or AGENT_SLOT_VOICE_DEFAULTS.get(provider, "")
    default_model = existing.get("model") or provider_model_default(values, provider)
    name = input_func(f"{provider} のスロット名 [{default_name}]: ").strip() or default_name
    cwd = input_func(f"{name} の作業ディレクトリ [{default_slot_cwd}]: ").strip() or default_slot_cwd
    voice = input_func(f"{name} のVOICEVOX話者ID。不要なら '-' [{default_voice or '未設定'}]: ").strip()
    model = input_func(
        f"{name} のモデル。スロット固有指定なしなら '-' [{default_model or 'CLI既定'}]: "
    ).strip()
    return format_slot_value(
        name,
        provider,
        cwd,
        voice=blank_if_none_word(voice or default_voice, VOICE_NONE_WORDS),
        model=blank_if_none_word(model or default_model, MODEL_NONE_WORDS),
    )


def blank_if_none_word(answer: str, none_words: frozenset[str]) -> str:
    """「指定なし」を表す語なら空文字にする。"""
    return "" if answer.lower() in none_words else answer


def format_slot_value(name: str, provider: str, cwd: str, *, voice: str, model: str) -> str:
    """スロットを `名前,provider,作業ディレクトリ[,話者[,モデル]]` の形にする。"""
    fields = [name, provider, cwd]
    if voice or model:
        fields.append(voice)
    if model:
        fields.append(model)
    return ",".join(fields)


def parse_agent_provider_list(raw: str) -> list[str]:
    """カンマ区切りのprovider指定を順序を保って正規化する。"""
    providers = [part.strip().lower() for part in raw.replace("、", ",").split(",")]
    return unique([provider for provider in providers if provider])


def current_agent_providers(values: dict[str, str]) -> list[str]:
    """現在の共通設定から利用中providerの一覧を返す。"""
    slots = read_agent_slot_values(values)
    if slots:
        return unique([slot["provider"] for slot in slots if slot.get("provider")])
    return parse_agent_provider_list(values.get("ARGOS_AGENT_PROVIDER", "codex"))


def read_agent_slot_values(values: dict[str, str]) -> list[dict[str, str]]:
    """ARGOS_AGENT_SLOT_Nを辞書の一覧として読む。"""
    slots: list[dict[str, str]] = []
    default_provider = values.get("ARGOS_AGENT_PROVIDER", "codex")
    default_cwd = values.get("ARGOS_AGENT_CWD") or values.get("ARGOS_CODEX_CWD") or DEFAULT_AGENT_CWD
    for index in agent_slot_indices(values):
        raw = values.get(f"ARGOS_AGENT_SLOT_{index}", "")
        if not raw:
            continue
        parts = [part.strip() for part in raw.split(",", 4)]
        if not parts or not parts[0]:
            continue
        slots.append(
            {
                "name": parts[0],
                "provider": parts[1] if len(parts) > 1 and parts[1] else default_provider,
                "cwd": parts[2] if len(parts) > 2 and parts[2] else default_cwd,
                "voice": parts[3] if len(parts) > 3 else "",
                "model": parts[4] if len(parts) > 4 else "",
            }
        )
    return slots


def provider_model_default(values: dict[str, str], provider: str) -> str:
    """provider全体の既存モデル設定をスロット入力時の既定値として返す。"""
    key = {
        "codex": "ARGOS_CODEX_MODEL",
        "claude": "ARGOS_CLAUDE_MODEL",
        "claudecode": "ARGOS_CLAUDE_MODEL",
        "antigravity": "ARGOS_ANTIGRAVITY_MODEL",
        "hermes": "ARGOS_HERMES_MODEL",
    }.get(provider, "")
    return values.get(key, "") if key else ""


def agent_slot_indices(values: dict[str, str]) -> list[int]:
    """定義済みARGOS_AGENT_SLOT_Nの番号を返す。"""
    indices: list[int] = []
    prefix = "ARGOS_AGENT_SLOT_"
    for key in values:
        if not key.startswith(prefix):
            continue
        suffix = key[len(prefix):]
        if suffix.isdigit():
            indices.append(int(suffix))
    return sorted(indices)


def first_slot_for_provider(slots: list[dict[str, str]], provider: str) -> dict[str, str]:
    """同じproviderの既存スロットがあれば返す。"""
    for slot in slots:
        if slot.get("provider") == provider:
            return slot
    return {}
