"""設定から ARGOS の部品を作る関数のテスト。"""

from __future__ import annotations

from dataclasses import replace as dataclasses_replace

from test_app import _settings

from argos.config.agent_slot import runtime_slot_key
from argos.config.settings import Settings
from argos.core import app_components
from argos.core.app_components import (
    audio_input_devices,
    build_addressing_judge,
    build_audio_input_stream,
    build_audio_player,
    build_audio_priority,
    build_dashboard_server_config,
    build_fast_router,
    build_lcd_display,
    build_recorder,
    build_stt_stream,
    build_tool_registry,
    input_profiles_with_legacy_knob,
    uses_stt_stream,
    voicevox_speakers_by_slot_key,
)
from argos.hardware.audio_input_stream import AudioInputStream
from argos.hardware.recording import Recorder, StreamRecorder
from argos.services.audio.volume_state import AudioState


def _real_run(**overrides: object) -> Settings:
    """dry_run を外した設定に、指定の項目を上書きして返す。"""
    return Settings(**{**_settings().__dict__, "dry_run": False, **overrides})


def test_uses_stt_stream_requires_flag_url_and_real_run():
    """有効化・URL・dry_run でないこと、のすべてがそろったときだけ使う。"""
    base = _real_run(stt_gateway_stream=True)
    assert uses_stt_stream(base)
    assert not uses_stt_stream(dataclasses_replace(base, stt_gateway_url=" "))
    assert not uses_stt_stream(dataclasses_replace(base, stt_gateway_stream=False))
    assert not uses_stt_stream(dataclasses_replace(base, dry_run=True))


def test_audio_input_stream_is_created_for_streaming_without_wakeword():
    """ウェイクワードを使わなくても、ストリーミングなら共有マイク入力を作る。"""
    settings = _real_run(wakeword_enabled=False, stt_gateway_stream=True)
    stream = build_audio_input_stream(settings, ("in",))
    assert isinstance(stream, AudioInputStream)
    # ウェイクワードを使わないので、録音が終わったらマイクを閉じる。
    assert stream._stop_when_idle is True
    with_wakeword = dataclasses_replace(settings, wakeword_enabled=True)
    assert build_audio_input_stream(with_wakeword, ("in",))._stop_when_idle is False
    assert build_audio_input_stream(dataclasses_replace(settings, stt_gateway_stream=False), ("in",)) is None


def test_recorder_uses_shared_input_when_available():
    """共有マイク入力があればそこから録り、なければ arecord で録る。"""
    settings = _real_run(wakeword_enabled=True)
    stream = build_audio_input_stream(settings, ("in",))
    assert isinstance(build_recorder(settings, ("in",), stream), StreamRecorder)
    assert isinstance(build_recorder(settings, ("in",), None), Recorder)


def test_audio_input_devices_falls_back_to_single_device():
    """入力機器の一覧が空なら、1台の入力機器だけを使う。"""
    assert audio_input_devices(dataclasses_replace(_settings(), audio_input_devices=())) == (
        _settings().audio.input_device,
    )
    assert audio_input_devices(dataclasses_replace(_settings(), audio_input_devices=("a", "b"))) == ("a", "b")


def test_stt_stream_is_built_only_when_streaming():
    """ストリーミングを使わない設定では /stream のクライアントを作らない。"""
    assert build_stt_stream(_settings()) is None
    assert build_stt_stream(_real_run(stt_gateway_stream=True)) is not None


def test_tool_registry_and_router_follow_settings(tmp_path):
    """ツール置き場は設定の場所から読み、振り分けは有効で dry_run でないときだけ作る。"""
    registry = build_tool_registry(dataclasses_replace(_settings(), router_tool_dirs=(str(tmp_path),)))
    assert build_fast_router(dataclasses_replace(_settings(), router_enabled=True), registry) is None
    assert build_fast_router(_real_run(router_enabled=False), registry) is None
    assert build_fast_router(_real_run(router_enabled=True), registry) is not None
    assert build_tool_registry(dataclasses_replace(_settings(), router_tool_dirs=())) is not None


def test_voicevox_speakers_are_keyed_by_slot():
    """話者を決めたスロットだけを、スロットキーで引ける。"""
    speakers = voicevox_speakers_by_slot_key(_settings())
    for slot in _settings().agent.slots:
        key = runtime_slot_key(slot.name, slot.provider)
        assert speakers.get(key) == slot.voicevox_speaker


def test_audio_priority_is_built_only_for_real_run_with_apps():
    """他アプリの音を譲る設定があり、dry_run でないときだけ見張りを作る。"""
    settings = _real_run(audio_yield_to_apps=("waydroid",), audio_yield_max_hold_seconds=7.0)
    audio = build_audio_player(settings, AudioState(volume=None, muted=None))
    assert build_audio_priority(settings, audio) is not None
    assert audio._max_hold_seconds == 7.0
    assert build_audio_priority(dataclasses_replace(settings, dry_run=True), audio) is None
    assert build_audio_priority(dataclasses_replace(settings, audio_yield_to_apps=()), audio) is None


def test_audio_player_prefers_saved_volume():
    """保存してある音量があればそれを使い、なければ設定の音量を使う。"""
    settings = _settings()
    assert build_audio_player(settings, AudioState(volume=33, muted=None)).volume == 33
    assert build_audio_player(settings, AudioState(volume=None, muted=None)).volume == settings.audio.output_volume


def test_lcd_display_passes_only_lcd_settings(monkeypatch):
    """LCD を有効にすると、LCD の設定だけを表示器へ渡す。"""
    received = []
    monkeypatch.setattr(
        app_components.St7789TextDisplay, "create", classmethod(lambda cls, lcd: received.append(lcd) or "lcd")
    )
    settings = dataclasses_replace(_settings(), lcd_enabled=True)

    assert build_lcd_display(settings) == "lcd"
    assert received == [settings.lcd]


def test_lcd_display_is_none_when_disabled_or_broken(monkeypatch):
    """LCD が無効なら作らず、初期化に失敗したら表示なしで続ける。"""
    assert build_lcd_display(dataclasses_replace(_settings(), lcd_enabled=False)) is None

    def broken(cls, lcd):
        """初期化の失敗を再現する。"""
        raise OSError("spi")

    monkeypatch.setattr(app_components.St7789TextDisplay, "create", classmethod(broken))
    assert build_lcd_display(dataclasses_replace(_settings(), lcd_enabled=True)) is None


def test_addressing_judge_only_for_intent_verification():
    """呼びかけを意図で確かめる設定のときだけ判定器を作る。"""
    assert build_addressing_judge(dataclasses_replace(_settings(), wakeword_verify="intent")) is not None
    assert build_addressing_judge(dataclasses_replace(_settings(), wakeword_verify="off")) is None


def test_legacy_knob_is_added_once():
    """古い設定のノブは、まだ製品別入力に無いときだけ加える。"""
    settings = dataclasses_replace(_settings(), ptt_knob_device="514c:8850")
    profiles = input_profiles_with_legacy_knob(settings)
    assert len(profiles) == len(settings.ptt.devices) + 1
    assert profiles[-1].id == "514c:8850"
    already = dataclasses_replace(settings, ptt_devices=profiles)
    assert input_profiles_with_legacy_knob(already) == profiles
    assert input_profiles_with_legacy_knob(dataclasses_replace(_settings(), ptt_knob_device="")) == tuple(
        _settings().ptt.devices
    )


def test_dashboard_server_config_follows_settings():
    """ダッシュボードの設定から、サーバーの待ち受けと表示の設定を作る。"""
    settings = _settings()
    config = build_dashboard_server_config(settings)
    assert (config.host, config.port) == (settings.dashboard.host, settings.dashboard.port)
    assert config.view.view_key == settings.dashboard.view_key
    assert config.tls.is_enabled == settings.dashboard.ssl
