"""config.yaml読込と旧.env移行のテスト。"""

import re

import pytest
import yaml

from argos.yaml_config import (
    apply_yaml_environment,
    load_yaml_environment,
    project_environment,
    write_yaml_from_environment,
)


def test_input_devices_json_round_trip(tmp_path):
    """機器プロファイルの配列をJSONへ渡し、YAMLへ戻しても内容を保つ。"""
    path = tmp_path / "config.yaml"
    payload = [{"id": "1:2", "preset": "media_ptt", "bindings": {"KEY_MUTE": "cancel"}}]
    path.write_text(yaml.safe_dump({"ptt": {"devices": payload}}))
    values = load_yaml_environment(path)
    output = tmp_path / "roundtrip.yaml"
    write_yaml_from_environment(values, output)
    assert yaml.safe_load(output.read_text())["ptt"]["devices"] == payload


def test_load_hierarchical_yaml(tmp_path):
    """階層設定とスロット配列を既存設定名へ変換する。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        """
dashboard:
  host: 0.0.0.0
  port: 8765
  enabled: true
  ssl: true
  camera_snapshot_path: /tmp/camera.jpg
audio:
  state_path: ~/.local/state/argos/audio.json
  listen_mode: vad
  silence_rms_threshold: 180
tts:
  delimiters: 。！？
  cache:
    enabled: false
    max_chars: 40
ptt:
  gpio: 17
  bluetooth_mac: DC:2C:26:08:75:08
  double_click_max_press_seconds: 0.6
  double_click_max_gap_seconds: 0.8
network:
  wifi_status_refresh_seconds: 15
runtime:
  dry_run: false
location:
  osrm_url: https://route.example
agents:
  codex:
    model: gpt-test
    extra_args:
      - --one
      - --two
agent:
  usage_commands:
    codex: python usage.py
  slots:
    - name: 車載Codex
      provider: codex
      cwd: /opt/argos
      voicevox_speaker: 8
      model: gpt-test
""",
        encoding="utf-8",
    )

    values = load_yaml_environment(path)

    assert values["ARGOS_DASHBOARD_HOST"] == "0.0.0.0"
    assert values["ARGOS_DASHBOARD_PORT"] == "8765"
    assert values["ARGOS_DASHBOARD_ENABLED"] == "true"
    assert values["ARGOS_DASHBOARD_SSL"] == "true"
    assert values["ARGOS_CAMERA_SNAPSHOT_PATH"] == "/tmp/camera.jpg"
    assert values["ARGOS_AUDIO_STATE_PATH"] == "~/.local/state/argos/audio.json"
    assert values["ARGOS_LISTEN_MODE"] == "vad"
    assert values["SILENCE_RMS_THRESHOLD"] == "180"
    assert values["ARGOS_PTT_BLUETOOTH_MAC"] == "DC:2C:26:08:75:08"
    assert values["ARGOS_PTT_DOUBLE_CLICK_MAX_PRESS_SECONDS"] == "0.6"
    assert values["ARGOS_PTT_DOUBLE_CLICK_MAX_GAP_SECONDS"] == "0.8"
    assert values["ARGOS_TTS_DELIMITERS"] == "。！？"
    assert values["ARGOS_TTS_CACHE_ENABLED"] == "false"
    assert values["ARGOS_TTS_CACHE_MAX_CHARS"] == "40"
    assert values["ARGOS_PTT_GPIO"] == "17"
    assert values["ARGOS_WIFI_STATUS_REFRESH_SECONDS"] == "15"
    assert values["DRY_RUN"] == "false"
    assert values["OSRM_URL"] == "https://route.example"
    assert "TTS_FILTER_DELIMITERS" not in values
    assert values["ARGOS_CODEX_MODEL"] == "gpt-test"
    assert values["ARGOS_CODEX_EXTRA_ARGS"] == "--one --two"
    assert values["ARGOS_AGENT_USAGE_COMMAND_CODEX"] == "python usage.py"
    slots = __import__("json").loads(values["ARGOS_AGENT_SLOTS_JSON"])
    assert slots == [
        {
            "name": "車載Codex",
            "provider": "codex",
            "cwd": "/opt/argos",
            "voicevox_speaker": 8,
            "model": "gpt-test",
        }
    ]


def test_process_environment_overrides_yaml(monkeypatch, tmp_path):
    """実プロセス環境はYAMLより優先する。"""
    path = tmp_path / "config.yaml"
    path.write_text("dashboard:\n  port: 9999\n  host: 0.0.0.0\n", encoding="utf-8")
    monkeypatch.setenv("ARGOS_DASHBOARD_PORT", "8765")
    monkeypatch.delenv("ARGOS_DASHBOARD_HOST", raising=False)

    apply_yaml_environment(path, {"ARGOS_DASHBOARD_PORT"})

    assert __import__("os").environ["ARGOS_DASHBOARD_PORT"] == "8765"
    assert __import__("os").environ["ARGOS_DASHBOARD_HOST"] == "0.0.0.0"


def test_project_environment_layers_non_empty_environment_over_yaml(monkeypatch, tmp_path):
    """ARGOS のフォルダの設定に、空でない環境変数だけを重ねる。作業フォルダの config.yaml は読まない。"""
    path = tmp_path / "settings.yaml"
    path.write_text("dashboard:\n  port: 9999\n  host: 0.0.0.0\n  token: from-yaml\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text("dashboard:\n  port: 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARGOS_CONFIG_FILE", str(path))
    monkeypatch.setenv("ARGOS_DASHBOARD_PORT", "8765")
    monkeypatch.setenv("ARGOS_DASHBOARD_TOKEN", " ")
    monkeypatch.delenv("ARGOS_DASHBOARD_HOST", raising=False)

    values = project_environment()

    assert values["ARGOS_DASHBOARD_PORT"] == "8765"
    assert values["ARGOS_DASHBOARD_HOST"] == "0.0.0.0"
    assert values["ARGOS_DASHBOARD_TOKEN"] == "from-yaml"


def test_project_environment_names_the_broken_file(monkeypatch, tmp_path):
    """設定ファイルを読めなければ、その場所を含む誤りにする。"""
    path = tmp_path / "broken.yaml"
    path.write_text("android: [", encoding="utf-8")
    monkeypatch.setenv("ARGOS_CONFIG_FILE", str(path))

    with pytest.raises(ValueError, match=re.escape(str(path))):
        project_environment()


def test_env_to_yaml_round_trip(tmp_path):
    """旧envの既知・未知設定とスロットをYAML経由で維持する。"""
    source = {
        "ARGOS_DASHBOARD_ENABLED": "true",
        "ARGOS_DASHBOARD_PORT": "8765",
        "ARGOS_CODEX_MODEL": "gpt-test",
        "ARGOS_AUDIO_STATE_PATH": "~/.local/state/argos/audio.json",
        "ARGOS_TTS_CACHE_DIR": "cache/custom",
        "ARGOS_PTT_GPIO": "17",
        "OSRM_URL": "https://route.example",
        "ARGOS_AGENT_SLOT_1": "作業,codex,/opt/argos,2,gpt-test",
        "CUSTOM_SECRET": "abc==",
    }
    path = tmp_path / "config.yaml"

    write_yaml_from_environment(source, path)
    loaded = load_yaml_environment(path)

    assert loaded["ARGOS_DASHBOARD_ENABLED"] == source["ARGOS_DASHBOARD_ENABLED"]
    assert loaded["ARGOS_DASHBOARD_PORT"] == source["ARGOS_DASHBOARD_PORT"]
    assert loaded["ARGOS_CODEX_MODEL"] == source["ARGOS_CODEX_MODEL"]
    assert loaded["ARGOS_AUDIO_STATE_PATH"] == source["ARGOS_AUDIO_STATE_PATH"]
    assert loaded["ARGOS_TTS_CACHE_DIR"] == source["ARGOS_TTS_CACHE_DIR"]
    assert loaded["ARGOS_PTT_GPIO"] == source["ARGOS_PTT_GPIO"]
    assert loaded["OSRM_URL"] == source["OSRM_URL"]
    assert loaded["CUSTOM_SECRET"] == source["CUSTOM_SECRET"]
    slots = __import__("json").loads(loaded["ARGOS_AGENT_SLOTS_JSON"])
    assert slots[0]["name"] == "作業"
    assert slots[0]["type"] == "local"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["dashboard"]["port"] == 8765
    assert data["audio"]["state_path"] == "~/.local/state/argos/audio.json"
    assert data["tts"]["cache"]["dir"] == "cache/custom"
    assert data["ptt"]["gpio"] == 17
    assert data["location"]["osrm_url"] == "https://route.example"
    assert data["agent"]["slots"][0]["name"] == "作業"
    assert "  slots:\n    - type: local" in path.read_text(encoding="utf-8")
    assert data["environment"]["CUSTOM_SECRET"] == "abc=="
    assert path.stat().st_mode & 0o777 == 0o600


def test_load_remote_slot_keeps_local_and_remote_order(tmp_path):
    """ローカルとリモートのスロット順序をYAMLどおり維持する。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        """
agent:
  slots:
    - type: remote
      name: 自宅
      url: https://home.example
      token: secret
      remote_name: 作業
      remote_provider: codex
    - type: local
      name: 車載
      provider: claude
      cwd: /opt/argos
""",
        encoding="utf-8",
    )

    slots = __import__("json").loads(load_yaml_environment(path)["ARGOS_AGENT_SLOTS_JSON"])

    assert [slot["name"] for slot in slots] == ["自宅", "車載"]
    assert slots[0]["type"] == "remote"


def test_invalid_yaml_reports_configuration_error(tmp_path):
    """壊れたYAMLは無視せず起動前に検出する。"""
    path = tmp_path / "config.yaml"
    path.write_text("dashboard:\n  port: [broken\n", encoding="utf-8")

    with pytest.raises(ValueError, match="config.yaml"):
        load_yaml_environment(path)


def test_audio_yield_settings_round_trip(tmp_path):
    """他アプリの再生中に発話を保留する設定を、YAMLと環境変数名の間で往復できる。"""
    path = tmp_path / "config.yaml"
    path.write_text("audio:\n  yield_to_apps:\n    - Waydroid\n    - Other\n  yield_release_seconds: 0.8\n", encoding="utf-8")

    values = load_yaml_environment(path)

    assert values["AUDIO_YIELD_TO_APPS"] == "Waydroid,Other"
    assert values["AUDIO_YIELD_RELEASE_SECONDS"] == "0.8"
    rewritten = tmp_path / "rewritten.yaml"
    write_yaml_from_environment(values, rewritten)
    assert yaml.safe_load(rewritten.read_text(encoding="utf-8"))["audio"]["yield_to_apps"] == ["Waydroid", "Other"]


def test_dashboard_sp_notice_seconds_from_yaml(tmp_path):
    """dashboard.sp_notice_seconds が既存の設定名へ変換される。"""
    path = tmp_path / "config.yaml"
    path.write_text("dashboard:\n  sp_notice_seconds: 12\n", encoding="utf-8")

    assert load_yaml_environment(path)["ARGOS_DASHBOARD_SP_NOTICE_SECONDS"] == "12"


def test_notice_speech_settings_from_yaml(tmp_path):
    """notice セクションが、既存の設定名へ変換される。"""
    path = tmp_path / "config.yaml"
    path.write_text("notice:\n  speak: false\n  speak_max_chars: 30\n  phrase_dir: /tmp/p\n", encoding="utf-8")

    values = load_yaml_environment(path)

    assert values["ARGOS_NOTICE_SPEAK"] == "false"
    assert values["ARGOS_NOTICE_SPEAK_MAX_CHARS"] == "30"
    assert values["ARGOS_NOTICE_PHRASE_DIR"] == "/tmp/p"


def test_android_control_section_is_passed_to_skill(tmp_path):
    """android の受け口の設定は、android-control スキルが読む環境変数になる。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        """
android:
  url: http://phone.example:8790
  token_file: ~/.config/argos/android-control.token
""",
        encoding="utf-8",
    )
    values = load_yaml_environment(path)
    assert values["ARGOS_ANDROID_URL"] == "http://phone.example:8790"
    assert values["ARGOS_ANDROID_TOKEN_FILE"] == "~/.config/argos/android-control.token"


def test_android_notice_lists_are_passed_as_json(tmp_path):
    """notice.androidのappsとmuteは、JSONにして渡し、旧env値からの変換でも配列に戻す。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        """
notice:
  speak: true
  android:
    enabled: true
    ollama_url: http://ollama.example:11434
    apps:
      - package: com.Slack
        name: Slack
    mute:
      - conversation: "#監視通知"
""",
        encoding="utf-8",
    )
    values = load_yaml_environment(path)
    assert values["ARGOS_NOTICE_SPEAK"] == "true"
    assert values["ARGOS_NOTICE_ANDROID_ENABLED"] == "true"
    assert values["ARGOS_NOTICE_ANDROID_OLLAMA_URL"] == "http://ollama.example:11434"
    assert values["ARGOS_NOTICE_ANDROID_APPS_JSON"] == '[{"package": "com.Slack", "name": "Slack"}]'
    assert values["ARGOS_NOTICE_ANDROID_MUTE_JSON"] == '[{"conversation": "#監視通知"}]'

    output = tmp_path / "migrated.yaml"
    write_yaml_from_environment(values, output)
    data = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert data["notice"]["speak"] is True
    assert data["notice"]["android"]["enabled"] is True
    assert data["notice"]["android"]["apps"] == [{"package": "com.Slack", "name": "Slack"}]
    assert data["notice"]["android"]["mute"] == [{"conversation": "#監視通知"}]


def test_stt_stream_settings_round_trip(tmp_path):
    """ストリーミングの設定と相槌の文言の一覧を、YAMLと環境変数名の間で往復できる。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        "stt:\n  stream: true\n  backchannel_min_interval_ms: 2500\n  backchannel_phrases:\n    - うん\n    - へえ\n",
        encoding="utf-8",
    )

    values = load_yaml_environment(path)

    assert values["STT_GATEWAY_STREAM"] == "true"
    assert values["STT_GATEWAY_BACKCHANNEL_MIN_INTERVAL_MS"] == "2500"
    assert values["STT_GATEWAY_BACKCHANNEL_PHRASES"] == "うん;へえ"
    rewritten = tmp_path / "rewritten.yaml"
    write_yaml_from_environment(values, rewritten)
    assert yaml.safe_load(rewritten.read_text(encoding="utf-8"))["stt"]["backchannel_phrases"] == ["うん", "へえ"]


def test_write_yaml_moves_remote_slots_and_usage_commands(tmp_path):
    """リモートのスロットと利用状況のコマンドを、エージェントの表へ移す。"""
    path = tmp_path / "config.yaml"

    write_yaml_from_environment(
        {
            "ARGOS_REMOTE_ARGOS_SLOTS": '[{"name": "書斎", "url": "http://x"}, "bad"]',
            "ARGOS_AGENT_USAGE_COMMAND_CODEX": "codex-usage",
        },
        path,
    )

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["agent"]["slots"] == [{"type": "remote", "name": "書斎", "url": "http://x"}]
    assert data["agent"]["usage_commands"] == {"codex": "codex-usage"}


@pytest.mark.parametrize("name", ["ARGOS_AGENT_SLOTS_JSON", "ARGOS_REMOTE_ARGOS_SLOTS"])
def test_write_yaml_rejects_slots_that_are_not_json_arrays(tmp_path, name):
    """スロットの JSON が配列でなければ、変数名を含めて入力エラーにする。"""
    with pytest.raises(ValueError, match=name):
        write_yaml_from_environment({name: '{"name": "x"}'}, tmp_path / "config.yaml")


def test_load_yaml_environment_treats_empty_file_as_no_settings(tmp_path):
    """中身が空の config.yaml は、設定なしとして読む。"""
    path = tmp_path / "config.yaml"
    path.write_text("", encoding="utf-8")

    assert load_yaml_environment(path) == {}
