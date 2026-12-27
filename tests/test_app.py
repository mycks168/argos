import json
import logging
import tempfile
import time
import wave
from contextlib import contextmanager
from dataclasses import replace as dataclasses_replace

import pytest

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings
from argos.core.agent_progress import AgentProgressAnnouncer, ProgressTiming
from argos.core.app import ArgosApp
from argos.core.runner_delivery import RunnerJob
from argos.core.slot_lookup import usage_provider
from argos.core.terminal_agent_stream import ask_for_terminal
from argos.services.agent.voice_hint import voice_prompt
from argos.services.auth.access_gate import hash_keyword
from argos.services.wakeword.addressing import (
    AddressingDecision,
    ConversationTurn,
    OllamaAddressingJudge,
)


class FakeTimer:
    """テスト内で任意に発火できるタイマー。"""

    timers = []

    def __init__(self, _interval, callback):
        """コールバックを保存する。"""
        self.callback = callback
        self.cancelled = False
        FakeTimer.timers.append(self)

    def start(self):
        """実タイマーのstart互換メソッド。"""
        return None

    def cancel(self):
        """タイマーをキャンセル済みにする。"""
        self.cancelled = True


class FakeThread:
    """テスト中に処理スレッドを実行せず開始だけ記録する。"""

    started = []

    def __init__(self, target=None, args=(), daemon=None, **_kwargs):
        """スレッドの実行対象を保存する。"""
        self.target = target
        self.args = args
        self.daemon = daemon

    def start(self):
        """実処理は行わず、開始されたことだけ記録する。"""
        FakeThread.started.append((self.target, self.args))


def _settings() -> Settings:
    return Settings(
        agent_provider="codex",
        agent_state_path="~/.argos/agent-sessions.json",
        stt_gateway_url="http://stt",
        stt_language="ja",
        stt_gateway_token="",
        tts_filter_url="http://filter",
        tts_filter_token="token",
        tts_delimiters="。！？!?",
        voicevox_url="http://voicevox",
        voicevox_speaker=2,
        voicevox_sample_rate=48000,
        voicevox_speed_scale=1.0,
        audio_input_device="in",
        audio_output_device="out",
        audio_output_card="",
        audio_output_volume=90,
        audio_state_path="",
        # 実機の通知の保存音声を、テストの偽の音声で汚さない。
        notice_phrase_dir=tempfile.mkdtemp(prefix="argos-test-phrases-"),
        audio_sample_rate=16000,
        lcd_enabled=False,
        lcd_width=76,
        lcd_height=284,
        lcd_x_offset=82,
        lcd_y_offset=18,
        lcd_dc_pin="D25",
        lcd_cs_pin="D5",
        lcd_reset_pin="D24",
        lcd_baudrate=4_000_000,
        lcd_font_path="",
        lcd_font_size=16,
        dashboard_enabled=False,
        dashboard_host="127.0.0.1",
        dashboard_port=8765,
        dashboard_token="",
        ptt_gpio=17,
        silence_rms_threshold=10,
        dry_run=True,
        agent_slots=(AgentSlot("作業", "codex", "/tmp"),),
        codex_home="",
        codex_model="",
        codex_sandbox="workspace-write",
        codex_bypass_sandbox=False,
        codex_approval_policy="on-request",
        codex_extra_args=(),
        antigravity_command="agy",
        antigravity_home="~/.gemini/antigravity-cli",
        antigravity_extra_args=(),
        greeting_enabled=False,
        greeting_state_path="",
        tts_cache_enabled=False,
    )


def test_current_agent_usage_provider_uses_remote_provider():
    """リモートスロットでは接続先プロバイダのローカル利用枠を参照する。"""
    remote_slot = AgentSlot(
        "mint-codex",
        "remote",
        "",
        slot_type="remote",
        remote_url="https://mint.example",
        remote_token="token",
        remote_name="作業",
        remote_provider="codex",
    )
    settings = Settings(**{**_settings().__dict__, "agent_slots": (remote_slot,)})

    assert usage_provider(settings, "mint-codex", "remote") == "codex"


class FakeRecorder:
    def __init__(self, *args):
        self.started = False
        self.cancelled = False
        self.recording = False

    @property
    def is_recording(self):
        return self.recording

    def start(self):
        self.started = True
        self.recording = True

    def stop(self):
        self.recording = False
        return "/tmp/u.wav"

    def cancel(self):
        self.cancelled = True
        self.recording = False


class FakeAudio:
    def __init__(self, *args):
        self.cancelled = False
        self.played = []
        self.volume = args[2]
        self.playing = False

    def cancel(self):
        self.cancelled = True

    def play_wav(self, wav):
        self.played.append(wav)

    @property
    def is_playing(self):
        return self.playing

    def set_volume(self, volume):
        self.volume = max(0, min(100, int(volume)))
        return self.volume


class FakeStt:
    def __init__(self, *args):
        pass

    def transcribe(self, wav):
        return "こんにちは"


class FakeLocalStt:
    available = True

    def __init__(self, *args):
        pass

    def transcribe(self, wav):
        return "ローカル認識"


class FakeCodex:
    def __init__(self, *args):
        self.current_name = "作業"
        self.current_provider = "codex"
        self.asked = []
        self.targeted = []

    def ask(self, text):
        self.asked.append(text)
        return "応答"

    def ask_stream(self, text):
        self.asked.append(text)
        yield "応答"

    def ask_slot_stream(self, name, provider, text):
        """選択状態を変えず指定スロットの応答を返す。"""
        self.targeted.append((name, provider, text))
        self.asked.append(text)
        yield "応答"

    def next_slot(self):
        self.current_name = "次"
        self.current_provider = "antigravity"
        return "次"

    def select_slot(self, name, provider):
        self.current_name = name
        self.current_provider = provider
        return name

    def reset_current(self):
        self.reset = True


class FakeFilter:
    def __init__(self, *args):
        pass

    def normalize(self, text):
        return f"正規化:{text}"


class FakeVoicevox:
    def __init__(self, *args):
        self.calls = []
        pass

    def synthesize(self, text, speaker=None):
        self.calls.append((text, speaker))
        return text.encode()


class FakeKokoro:
    def __init__(self, *args):
        pass

    def synthesize(self, text):
        return f"kokoro:{text}".encode()


@pytest.fixture(autouse=True)
def cleanup_slot_announcers(monkeypatch):
    """テストが予約した非同期案内を終了時に取り消し、次のテストへ持ち越さない。"""
    from argos.core.slot_announcer import SlotAnnouncer

    announcers = []
    def create(*args, **kwargs):
        """作成した案内係を後片付け用に保存する。"""
        announcer = SlotAnnouncer(*args, **kwargs)
        announcers.append(announcer)
        return announcer
    monkeypatch.setattr("argos.core.app.SlotAnnouncer", create)
    yield
    for announcer in announcers:
        announcer.cancel()
        worker = announcer._worker
        if worker is not None and hasattr(worker, "join"):
            worker.join(timeout=2)


def _patch_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("argos.core.app_components.Recorder", FakeRecorder)
    monkeypatch.setattr("argos.core.app_components.AudioPlayer", FakeAudio)
    monkeypatch.setattr("argos.core.app_components.SttGatewayClient", FakeStt)
    monkeypatch.setattr("argos.core.app_components.FasterWhisperClient", FakeLocalStt)
    monkeypatch.setattr("argos.core.app.create_agent_client", FakeCodex)
    monkeypatch.setattr("argos.core.app.TtsFilterClient", FakeFilter)
    monkeypatch.setattr("argos.core.app_components.VoicevoxClient", FakeVoicevox)
    monkeypatch.setattr("argos.core.app_components.KokoroClient", FakeKokoro)


def test_handle_text_dry_run(monkeypatch, capsys):
    _patch_app(monkeypatch)
    monkeypatch.setattr("random.choice", lambda phrases: phrases[0])
    app = ArgosApp(_settings())

    app._voice_turn.handle_text("依頼")

    assert app._agent.asked == [voice_prompt("依頼", has_first_reply=False)]
    snapshot = app._dashboard_state.snapshot()
    assert [message["role"] for message in snapshot["messages"]] == ["user", "assistant"]
    assert snapshot["messages"][1]["text"] == "応答"
    assert snapshot["status"]["code"] == "ready"
    assert snapshot["status"]["label"] == "待機中"
    output = capsys.readouterr().out
    assert "わかった。少し待ね" in output or "わかった。少し待ってね" in output
    assert "ARGOS> 応答" in output


def test_handle_text_agent_rate_limit_error(monkeypatch, capsys):
    """エージェントがレートリミットエラーを返した際に音声で報告されることをテストする。"""
    _patch_app(monkeypatch)

    class FakeCodexWithError:
        def __init__(self, settings):
            self.current_name = "作業"
            self.current_provider = "codex"

        def ask_stream(self, text: str):
            raise RuntimeError("Rate Limit Exceeded")

    monkeypatch.setattr("argos.core.app.create_agent_client", FakeCodexWithError)
    app = ArgosApp(_settings())

    app._voice_turn.handle_text("依頼")

    output = capsys.readouterr().out
    assert "リミット制限に達しました" in output


def test_handle_text_agent_general_error(monkeypatch, capsys):
    """エージェントが一般的なエラーを返した際に音声で報告されることをテストする。"""
    _patch_app(monkeypatch)

    class FakeCodexWithError:
        def __init__(self, settings):
            self.current_name = "作業"
            self.current_provider = "codex"

        def ask_stream(self, text: str):
            raise RuntimeError("Connection Timeout")

    monkeypatch.setattr("argos.core.app.create_agent_client", FakeCodexWithError)
    app = ArgosApp(_settings())

    app._voice_turn.handle_text("依頼")

    output = capsys.readouterr().out
    assert "エージェントの応答取得に失敗しました" in output


def test_dashboard_shows_current_agent_slot(monkeypatch):
    """起動時の現在スロットをダッシュボード状態へ反映する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    snapshot = app._dashboard_state.snapshot()

    assert snapshot["agent"]["name"] == "作業"
    assert snapshot["agent"]["provider"] == "codex"


def test_dashboard_shows_current_slot_model(monkeypatch):
    """現在スロットのモデルをダッシュボード状態へ反映する。"""
    _patch_app(monkeypatch)
    settings = _settings()
    slot = AgentSlot("作業", "codex", "/tmp", model="gpt-test")
    app = ArgosApp(Settings(**{**settings.__dict__, "agent_slots": (slot,)}))

    snapshot = app._dashboard_state.snapshot()

    assert snapshot["agent"]["model"] == "gpt-test"
    assert snapshot["slots"][0]["model"] == "gpt-test"


def test_deliver_runner_result_speaks_current_slot_response(monkeypatch, capsys):
    """Runnerで完了した現在スロットの未配信応答は自動で読み上げる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._runner_delivery.deliver_result(RunnerJob("job-1", "作業", "codex", result="Runner応答"))
    assert app._pending_responses.thread is not None
    app._pending_responses.thread.join(timeout=1)

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["messages"][-1]["text"] == "Runner応答"
    assert snapshot["notifications"][-1]["title"] == "作業 応答完了"
    assert app._pending_slot_speech.peek("codex\0作業") == ""
    assert "Runner応答" in capsys.readouterr().out


def test_deliver_runner_result_keeps_other_slot_unread(monkeypatch):
    """Runnerで完了した別スロットの未配信応答は未読として保持する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._runner_delivery.deliver_result(RunnerJob("job-1", "調査", "antigravity", result="Runner応答"))

    snapshot = app._dashboard_state.snapshot()
    slots = {(slot["provider"], slot["name"]): slot for slot in snapshot["slots"]}
    assert snapshot["notifications"][-1]["title"] == "調査 応答完了"
    assert slots[("antigravity", "調査")]["unread"] is True
    assert app._pending_slot_speech.peek("antigravity\0調査") == "Runner応答"

    app._dashboard_state.set_agent("調査", "antigravity")
    assert app._dashboard_state.snapshot()["messages"][-1]["text"] == "Runner応答"


def test_deliver_terminal_runner_result_only_updates_dashboard(monkeypatch):
    """Terminal向け未配信応答は画面へ残すが母艦TTSへ二重配信しない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._runner_delivery.deliver_result(RunnerJob("job-1", "作業", "codex", result="Terminal応答", response_target="terminal"))

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["messages"][-1]["text"] == "Terminal応答"
    assert snapshot["notifications"][-1]["title"] == "作業 端末応答完了"
    assert app._pending_slot_speech.is_empty()


def test_deliver_terminal_runner_result_completes_partial_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """切断後に回収した完成回答は途中メッセージを補完し、重複追加しない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.add_message_to_slot("作業", "codex", "assistant", "回答の途中")

    app._runner_delivery.deliver_result(RunnerJob("job-1", "作業", "codex", result="回答の途中から最後まで", response_target="terminal"))

    assistant_messages = [
        message
        for message in app._dashboard_state.snapshot()["messages"]
        if message["role"] == "assistant"
    ]
    assert [message["text"] for message in assistant_messages] == ["回答の途中から最後まで"]


def test_terminal_agent_stream_sets_terminal_response_target(monkeypatch):
    """端末ターンのエージェント実行中だけ応答先をterminalへ切り替える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    targets = []

    @contextmanager
    def response_target(target):
        targets.append(("enter", target))
        try:
            yield
        finally:
            targets.append(("exit", target))

    app._agent.response_target = response_target

    assert list(ask_for_terminal(app._agent, "端末入力", ("", ""))) == ["応答"]
    assert targets == [("enter", "terminal"), ("exit", "terminal")]


def test_deliver_runner_error_adds_notification(monkeypatch):
    """Runnerで失敗した未配信ジョブを通知へ反映する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._runner_delivery.deliver_error(RunnerJob("job-1", "作業", "codex", status="failed", error="失敗しました"))

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["notifications"][-1]["source"] == "作業 Runner"
    assert snapshot["notifications"][-1]["priority"] == "high"


def test_double_click_updates_agent_and_clears_listening_status(monkeypatch):
    """スロット切替後は現在スロット表示を更新し、録音中表示を残さない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.set_status("listening", "録音中")

    app._slot_cycler.next_slot()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["agent"]["name"] == "次"
    assert snapshot["agent"]["provider"] == "antigravity"
    assert snapshot["status"]["code"] == "ready"
    assert snapshot["status"]["label"] == "待機中"


def test_slot_switch_during_synthesis_discards_old_announcement(monkeypatch):
    """合成待ちでも次のボタンを処理でき、古い合成音声は再生しない。"""
    import threading

    _patch_app(monkeypatch)
    app = ArgosApp(dataclasses_replace(_settings(), dry_run=False))
    app._slot_announcer._delay = 0
    started, release, done = (threading.Event() for _ in range(3))
    names = iter(["最初", "最後"])
    def next_slot():
        """順に別のスロットへ切り替える。"""
        app._agent.current_name = next(names)
        return app._agent.current_name
    def synthesize(text):
        """最初の音声合成だけ保留する。"""
        if "最初" in text:
            started.set()
            assert release.wait(2)
        return text.encode()
    played = []
    def play(wav):
        """再生された音声を記録する。"""
        played.append(wav.decode())
        done.set()
        return True
    monkeypatch.setattr(app._agent, "next_slot", next_slot)
    monkeypatch.setattr(app._speech._synthesizer, "synthesize", synthesize)
    monkeypatch.setattr(app._audio, "play_wav", play)
    app._slot_cycler.next_slot()
    assert started.wait(1)
    app._slot_cycler.next_slot()
    assert app._agent.current_name == "最後"
    release.set()
    assert done.wait(2)
    assert len(played) == 1 and "最後" in played[0]


def test_slot_switch_interrupts_playing_announcement(monkeypatch):
    """すでに話し始めた案内も次の切替操作で中断する。"""
    import threading

    _patch_app(monkeypatch)
    app = ArgosApp(dataclasses_replace(_settings(), dry_run=False))
    app._slot_announcer._delay = 0
    started, interrupted, done = (threading.Event() for _ in range(3))
    played = []
    def play(wav):
        """最初の再生をキャンセルされるまで保留する。"""
        played.append(wav)
        if len(played) == 1:
            started.set()
            assert interrupted.wait(2)
            return False
        done.set()
        return True
    def cancel():
        """再生開始後のキャンセルだけを記録する。"""
        if started.is_set():
            interrupted.set()
    monkeypatch.setattr(app._speech._synthesizer, "synthesize", lambda text: text.encode())
    monkeypatch.setattr(app._audio, "play_wav", play)
    monkeypatch.setattr(app._audio, "cancel", cancel)
    app._slot_cycler.next_slot()
    assert started.wait(1)
    app._slot_cycler.next_slot()
    assert interrupted.is_set() and done.wait(2)
    assert len(played) == 2


def test_slot_announcement_cancelled_before_speech_and_shutdown(monkeypatch):
    """取り消し済み、または停止中の案内と未読応答を開始しない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._pending_slot_speech.put("codex\0作業", "未読")
    app._slot_announcer._announce("古い", lambda: True)
    app._shutdown.set()
    app._slot_announcer._announce("停止中", lambda: False)
    assert app._pending_responses.thread is None
    assert app._pending_slot_speech.peek("codex\0作業") == "未読"


def test_bluetooth_previous_slot_uses_ptt_cycle_order(monkeypatch):
    """巻き戻しキーで巡回対象の前のスロットを選ぶ。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "agent_slots": (
                AgentSlot("作業", "codex", "/tmp"),
                AgentSlot("除外", "claude", "/tmp", ptt_cycle=False),
                AgentSlot("前", "antigravity", "/tmp"),
            ),
        }
    )
    app = ArgosApp(settings)

    app._slot_cycler.previous_slot()

    assert app._agent.current_name == "前"
    assert app._agent.current_provider == "antigravity"


def test_previous_slot_without_slots_does_nothing(monkeypatch):
    """スロットが1つもなければ、巻き戻しキーでは何もしない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "agent_slots": ()}))
    announced = []
    monkeypatch.setattr(app._slot_announcer, "request", announced.append)

    app._slot_cycler.previous_slot()

    assert announced == []


def test_bluetooth_short_press_uses_gpio_ptt_cancel_behavior(monkeypatch):
    """Bluetooth再生キーの短押しは送信せず録音を破棄する。"""
    _patch_app(monkeypatch)
    times = iter([1.0, 1.1])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    app = ArgosApp(_settings())

    app._bluetooth_button.handle_press()
    app._bluetooth_button.handle_release()

    assert app._recorder.cancelled is True
    assert app._worker is None
    assert app._dashboard_state.snapshot()["status"]["code"] == "ready"


def test_cancel_clears_listening_status(monkeypatch):
    """短押しキャンセル後は録音中表示を待機中へ戻す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.set_status("listening", "録音中")

    app._ptt.cancel()

    snapshot = app._dashboard_state.snapshot()
    assert app._recorder.cancelled is True
    assert snapshot["status"]["code"] == "ready"


def test_pending_slot_response_resets_status(monkeypatch):
    """未読応答の読み上げ後は読み上げ中のまま残さず待機中へ戻す（症状②）。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    token = app._status.current_generation()
    app._status.set(token, "speaking")

    app._pending_responses._speak("応答本文", "codex\0作業")

    assert app._dashboard_state.snapshot()["status"]["code"] == "ready"


def test_locked_ptt_shows_auth_recording_status(monkeypatch):
    """ロック中のPTT録音は本人確認用の録音表示にする。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)

    app._ptt.press()
    snapshot = app._dashboard_state.snapshot()
    assert app._recorder.started is True
    assert snapshot["status"]["code"] == "auth_listening"
    assert snapshot["status"]["label"] == "本人確認録音中"

    app._ptt.release()
    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "authenticating"
    assert snapshot["status"]["label"] == "本人確認中"


def test_locked_double_click_switches_slot_without_auth_release(monkeypatch):
    """ロック中のPTTダブルクリックは本人確認処理へ流さずスロットだけ切り替える。"""
    _patch_app(monkeypatch)
    times = iter([1.00, 1.10, 1.30, 1.40])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    FakeTimer.timers = []
    monkeypatch.setattr("argos.hardware.button.Timer", FakeTimer)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)

    app._button.handle_press()
    app._button.handle_release()
    app._button.handle_press()
    app._button.handle_release()

    snapshot = app._dashboard_state.snapshot()
    assert FakeTimer.timers[-1].cancelled is True
    assert app._recorder.cancelled is True
    assert app._worker is None
    assert snapshot["agent"]["name"] == "次"
    assert snapshot["status"]["code"] == "locked"


def test_dashboard_control_restart_stops_app_and_marks_restart(monkeypatch):
    """再起動の操作を受けたら、応答を返したあとで止まり、再起動を求められたことを覚える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    monkeypatch.setattr("argos.core.app.RESTART_DELAY_SECONDS", 0)
    assert app.restart_requested is False

    assert app._dashboard_control.handle({"action": "restart_argos"}) == {"restarting": True}
    assert app.restart_requested is True
    assert app._shutdown.wait(2)


def test_dashboard_control_restart_is_rejected_in_dry_run(monkeypatch):
    """dry-runでは、再起動の操作を受け付けない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    with pytest.raises(ValueError, match="dry-run"):
        app._dashboard_control.handle({"action": "restart_argos"})
    assert app.restart_requested is False


def test_dashboard_control_updates_mute_state(monkeypatch):
    """ダッシュボード操作でミュート状態を切り替える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._dashboard_control.handle({"action": "mute"}) == {"muted": True, "volume": 90, "microphone_enabled": True}
    snapshot = app._dashboard_state.snapshot()
    assert app._audio.cancelled is True
    assert snapshot["audio"]["muted"] is True
    assert snapshot["status"]["code"] == "ready"

    assert app._dashboard_control.handle({"action": "unmute"}) == {"muted": False, "volume": 90, "microphone_enabled": True}
    snapshot = app._dashboard_state.snapshot()
    assert snapshot["audio"]["muted"] is False
    assert snapshot["status"]["code"] == "ready"


def test_dashboard_control_updates_audio_volume(monkeypatch):
    """ダッシュボード操作で読み上げ音量を変更する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._dashboard_control.handle({"action": "set_volume", "volume": 42}) == {
        "muted": False,
        "volume": 42,
        "microphone_enabled": True,
    }
    snapshot = app._dashboard_state.snapshot()

    assert app._audio.volume == 42
    assert snapshot["audio"]["volume"] == 42


def test_dashboard_control_resets_current_agent_session(monkeypatch):
    """ダッシュボード操作で現在スロットのエージェントセッションをリセットする。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    result = app._dashboard_control.handle({"action": "reset_agent_session"})
    snapshot = app._dashboard_state.snapshot()

    assert result == {
        "muted": False,
        "volume": 90,
        "session_reset": True,
        "slot": {"name": "作業", "provider": "codex"},
    }
    assert app._agent.reset is True
    assert snapshot["notifications"][0]["title"] == "セッションリセット"
    assert snapshot["notifications"][0]["source"] == "ARGOS"


def test_dashboard_control_updates_microphone_state(monkeypatch):
    """ダッシュボード操作でマイク受付状態を切り替える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._dashboard_control.handle({"action": "disable_microphone"}) == {
        "muted": False,
        "volume": 90,
        "microphone_enabled": False,
    }
    snapshot = app._dashboard_state.snapshot()
    assert snapshot["microphone"]["enabled"] is False

    app._ptt.press()
    assert app._recorder.started is False

    assert app._wakeword.on_detected() is False

    assert app._dashboard_control.handle({"action": "enable_microphone"}) == {
        "muted": False,
        "volume": 90,
        "microphone_enabled": True,
    }
    assert app._dashboard_state.snapshot()["microphone"]["enabled"] is True


def test_dashboard_notification_event_can_speak(monkeypatch, capsys):
    """外部通知イベントを読み上げ通知として処理できる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._notification_announcer.announce({"type": "notification", "title": "予定", "text": "旅費申請", "speak": True})

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["display_activity"]["sequence"] == 1
    output = capsys.readouterr().out
    assert "予定。旅費申請" in output


def test_dashboard_notification_sound_alarm_or_chime(monkeypatch):
    """sound: "alarm" はアラーム音、それ以外の真値は起動ジングルを鳴らす。"""
    _patch_app(monkeypatch)
    app = ArgosApp(dataclasses_replace(_settings(), dry_run=False))
    played = []
    monkeypatch.setattr(app._audio, "play_wav", lambda wav: played.append(wav) or True)
    monkeypatch.setattr("argos.core.notification_announcer.build_alarm_sound", lambda rate: b"ALARM")
    monkeypatch.setattr("argos.core.notification_announcer.build_startup_chime", lambda rate: b"CHIME")
    app._notification_announcer.announce({"type": "notification", "title": "x", "sound": "alarm"})
    app._notification_announcer.announce({"type": "notification", "title": "x", "sound": True})
    assert played == [b"ALARM", b"CHIME"]


@pytest.mark.parametrize("speak", [True, False])
def test_dashboard_notification_with_speak_is_read_once(monkeypatch, speak):
    """speak を指定した外部通知は、通知の読み上げ係には渡しても読まれない（外部通知の処理だけが読む）。"""
    from argos.services.dashboard.event_payloads import apply_event
    from argos.services.notice_speech import build_plan

    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    seen = []
    app._dashboard_state.add_notification_listener(seen.append)
    apply_event(app._dashboard_state, {"type": "notification", "title": "終わったよ", "source": "タイマー", "speak": speak})
    apply_event(app._dashboard_state, {"type": "notification", "title": "お知らせ", "source": "外部"})
    assert seen[0]["sender_speaks"] is True and build_plan(seen[0]) is None
    assert "sender_speaks" not in seen[1] and build_plan(seen[1]) is not None
    assert any(item["title"] == "終わったよ" for item in app._dashboard_state.snapshot()["notifications"])
    spoken = []
    monkeypatch.setattr(app._speech, "speak_status", spoken.append)
    app._notification_announcer.announce({"title": "終わったよ", "speak": speak})
    assert spoken == (["終わったよ"] if speak else [])


def test_app_restores_audio_state(monkeypatch, tmp_path):
    """起動時に保存済みの音量とミュート状態を復元する。"""
    _patch_app(monkeypatch)
    state_path = tmp_path / "audio-state.json"
    state_path.write_text('{"volume": 37, "muted": true}', encoding="utf-8")
    settings = Settings(**{**_settings().__dict__, "audio_state_path": str(state_path)})

    app = ArgosApp(settings)
    snapshot = app._dashboard_state.snapshot()

    assert app._audio.volume == 37
    assert app._speech.is_muted() is True
    assert snapshot["audio"]["volume"] == 37
    assert snapshot["audio"]["muted"] is True


def test_dashboard_audio_controls_persist_state(monkeypatch, tmp_path):
    """ダッシュボード操作で変更した音量とミュート状態を保存する。"""
    _patch_app(monkeypatch)
    state_path = tmp_path / "audio-state.json"
    settings = Settings(**{**_settings().__dict__, "audio_state_path": str(state_path)})
    app = ArgosApp(settings)

    app._dashboard_control.handle({"action": "set_volume", "volume": 42})
    app._dashboard_control.handle({"action": "mute"})

    assert json.loads(state_path.read_text(encoding="utf-8")) == {"volume": 42, "muted": True}


def test_mute_does_not_override_listening_status(monkeypatch):
    """ミュート状態は録音中表示を上書きしない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.set_status("listening", "録音中")

    app._dashboard_control.set_muted(True)

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["audio"]["muted"] is True
    assert snapshot["status"]["code"] == "listening"


def test_process_recording_uses_stt_and_returns_idle(monkeypatch, capsys):
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    monkeypatch.setattr("random.choice", lambda phrases: phrases[0])
    app = ArgosApp(_settings())

    app._voice_turn.process_recording()

    assert app._agent.asked == [voice_prompt("こんにちは", has_first_reply=False)]
    assert app._button.state.value == "idle"
    assert "ARGOS> 応答" in capsys.readouterr().out


def test_process_recording_sends_low_rms_ptt_to_stt(monkeypatch):
    """PTT録音は小さい声でもRMSだけでは破棄しない。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 69)
    app = ArgosApp(_settings())

    app._voice_turn.process_recording()

    assert app._agent.asked == [voice_prompt("こんにちは", has_first_reply=False)]


def test_process_recording_greets_on_first_interaction(monkeypatch, capsys, tmp_path):
    """起動時ではなく最初の発話処理時に挨拶する。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "greeting_enabled": True,
            "greeting_state_path": str(tmp_path / "greeting.json"),
        }
    )
    app = ArgosApp(settings)

    app._voice_turn.process_recording()

    output = capsys.readouterr().out
    assert any(greeting in output for greeting in ("おはよう。", "こんにちは。", "こんばんは。"))


def test_locked_recording_does_not_reach_codex(monkeypatch):
    """未認証の発話はCodexへ送らない。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: "違う言葉"

    app._voice_turn.process_recording()

    snapshot = app._dashboard_state.snapshot()
    assert app._agent.asked == []
    assert snapshot["status"]["code"] == "locked"
    assert snapshot["notifications"][0]["title"] == "本人確認 エラー"


def test_empty_transcript_adds_notification(monkeypatch):
    """文字起こし結果が空の場合はログ確認用に通知を残し、エージェントへ送らない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: ""
    app._local_stt.transcribe = lambda _wav: ""

    app._voice_turn.process_recording()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["notifications"][0]["title"] == "文字起こし エラー"
    assert snapshot["notifications"][0]["text"] == "音声を認識できませんでした。"
    # 認証済みでも空文字はエージェントへ送らず、空の会話も残さない
    assert app._agent.asked == []
    assert snapshot["messages"] == []


class _FakeWakeWordListener:
    """arm/disarm 呼び出しを記録する追いかけ受付用のダミーlistener。"""

    def __init__(self):
        self.armed = 0
        self.disarmed = 0

    def arm_followup(self):
        self.armed += 1

    def disarm_followup(self):
        self.disarmed += 1


def test_wakeword_followup_skips_wakeword_requirement(monkeypatch):
    """追いかけ受付の録音は、呼びかけを確かめる設定でもエージェントへ送る。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_verify": "wakeword"})
    app = ArgosApp(settings)
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: "今日の天気は"
    app._local_stt.transcribe = lambda _wav: "今日の天気は"

    app._wakeword.process_recording("/tmp/argos-followup-test.wav", followup=True)

    assert app._agent.asked == [voice_prompt("今日の天気は", has_first_reply=False)]


def test_wakeword_requirement_discards_without_wakeword(monkeypatch):
    """通常のウェイクワード経路では呼びかけが無いとエージェントへ送らない。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_verify": "wakeword"})
    app = ArgosApp(settings)
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: "今日の天気は"
    app._local_stt.transcribe = lambda _wav: "今日の天気は"

    app._wakeword.process_recording("/tmp/argos-followup-test.wav", followup=False)

    assert app._agent.asked == []


def test_wakeword_requirement_saves_false_positive_candidate(monkeypatch, tmp_path):
    """呼びかけなしで破棄した音声を、文字起こしの本文なしで誤検知候補として保存する。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "wakeword_verify": "wakeword",
            "wakeword_false_positive_dir": str(tmp_path / "candidates"),
        }
    )
    app = ArgosApp(settings)
    wav_path = tmp_path / "wakeword.wav"
    wav_path.write_bytes(b"RIFF-test-audio")
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: "周囲の会話"

    app._wakeword.process_recording(str(wav_path), followup=False)

    saved = list((tmp_path / "candidates" / "hard_negative").glob("*/metadata.json"))
    assert len(saved) == 1
    metadata = json.loads(saved[0].read_text(encoding="utf-8"))
    assert metadata["reason"] == "wakeword_missing"
    assert "transcript" not in metadata


def test_wakeword_followup_does_not_save_empty_transcript(monkeypatch, tmp_path):
    """追いかけ受付の空文字起こしはウェイクワード誤検知候補に含めない。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "wakeword_false_positive_dir": str(tmp_path / "candidates"),
        }
    )
    app = ArgosApp(settings)
    wav_path = tmp_path / "followup.wav"
    wav_path.write_bytes(b"RIFF-test-audio")
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: ""
    app._local_stt.transcribe = lambda _wav: ""

    app._wakeword.process_recording(str(wav_path), followup=True)

    assert not (tmp_path / "candidates").exists()


def test_wakeword_turn_arms_followup_window(monkeypatch):
    """応答が完了したら追いかけ受付窓を開き、継続受付表示にする。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: "こんにちは"
    app._local_stt.transcribe = lambda _wav: "こんにちは"
    fake = _FakeWakeWordListener()
    app._wakeword.listener = fake

    app._wakeword.process_recording("/tmp/argos-followup-test.wav", followup=False)

    assert app._agent.asked == [voice_prompt("こんにちは", has_first_reply=False)]
    assert fake.armed == 1
    assert app._dashboard_state.status_code() == "followup"


def test_followup_window_not_armed_when_disabled(monkeypatch):
    """followup秒数が0なら窓を開かない。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_followup_seconds": 0.0})
    app = ArgosApp(settings)
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _wav: 100)
    app._stt.transcribe = lambda _wav: "こんにちは"
    app._local_stt.transcribe = lambda _wav: "こんにちは"
    fake = _FakeWakeWordListener()
    app._wakeword.listener = fake

    app._wakeword.process_recording("/tmp/argos-followup-test.wav", followup=False)

    assert fake.armed == 0
    assert app._dashboard_state.status_code() == "ready"


def test_followup_expired_reverts_status(monkeypatch):
    """追いかけ受付窓が締め切られたら待機表示へ戻す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._status.set_display("followup")

    app._wakeword.on_followup_expired()

    assert app._dashboard_state.status_code() == "ready"


def test_startup_auth_prompt_is_spoken_when_locked(monkeypatch, capsys):
    """起動後に未認証なら本人確認を促す。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)

    app._auth_coord.announce_required()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "locked"
    assert snapshot["status"]["label"] == "ロック中"
    assert "本人確認をしてください。" in capsys.readouterr().out


def test_auth_expiry_updates_ready_dashboard_to_locked(monkeypatch):
    """待機中に認証が切れたらロック中表示へ戻す。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)
    app._auth.verify_keyword("解除")
    app._dashboard_state.set_status("ready", "待機中")

    app._auth.lock()
    app._auth_coord._refresh_status()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "locked"
    assert snapshot["status"]["label"] == "ロック中"


def test_run_initializes_gpio_before_auth_prompt(monkeypatch):
    """本人確認案内の読み上げ前にPTT入力を初期化する。"""
    _patch_app(monkeypatch)
    events = []
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "startup_sound_enabled": False,
            "startup_splash_seconds": 0,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )

    def fake_gpio(*_args):
        events.append("gpio")
        return object()

    monkeypatch.setattr("argos.core.app.GpioPttInput", fake_gpio)
    app = ArgosApp(settings)
    original_speak_status = app._speech.speak_status

    def speak_status(text):
        events.append("speak")
        original_speak_status(text)

    def sleep_once(_seconds):
        app._shutdown.set()

    app._speech.speak_status = speak_status
    monkeypatch.setattr("argos.core.app.time.sleep", sleep_once)

    app.run()

    assert events[:2] == ["gpio", "speak"]


def test_run_skips_gpio_when_ptt_gpio_is_empty(monkeypatch):
    """PTT GPIO未設定ならGPIO入力を初期化しない。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "ptt_gpio": None,
            "dry_run": False,
            "startup_sound_enabled": False,
            "startup_splash_seconds": 0,
            "auth_enabled": False,
        }
    )
    called = []

    def fake_gpio(*_args):
        called.append("gpio")
        return object()

    def sleep_once(_seconds):
        app._shutdown.set()

    monkeypatch.setattr("argos.core.app.GpioPttInput", fake_gpio)
    monkeypatch.setattr("argos.core.app.time.sleep", sleep_once)
    app = ArgosApp(settings)

    app.run()

    assert called == []


def test_auth_warning_repeats_until_authenticated(monkeypatch):
    """未認証が続いたら案内を繰り返し、認証後に止める。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_warning_delay_seconds": 0,
            "auth_alert_delay_seconds": 30,
            "auth_warning_interval_seconds": 0.01,
        }
    )
    app = ArgosApp(settings)

    app._auth_coord._start_warning_timer(0)
    import time

    time.sleep(0.03)
    app._auth.verify_keyword("解除")
    app._auth_coord.stop_warning()

    snapshot = app._dashboard_state.snapshot()
    assert app._audio.played
    assert snapshot["status"]["code"] == "locked"


def test_auth_warning_is_suppressed_while_recording(monkeypatch):
    """録音中は本人確認案内を読み上げず、マイクへの回り込みを避ける。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_warning_delay_seconds": 0,
            "auth_alert_delay_seconds": 0,
            "auth_warning_interval_seconds": 0.01,
        }
    )
    app = ArgosApp(settings)
    app._recorder.recording = True

    app._auth_coord._start_warning_timer(0)
    import time

    time.sleep(0.03)
    app._auth_coord.stop_warning()

    assert not app._audio.played


def test_auth_warning_enters_alert_mode_after_delay(monkeypatch):
    """警戒モード遅延を超えたら警戒中に切り替える。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_warning_delay_seconds": 0,
            "auth_alert_delay_seconds": 0,
            "auth_warning_interval_seconds": 0.05,
        }
    )
    app = ArgosApp(settings)

    app._auth_coord._start_warning_timer(0)
    import time

    time.sleep(0.03)
    app._auth_coord.stop_warning()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "alert"
    assert snapshot["status"]["label"] == "警戒中"


def test_keyword_unlock_does_not_send_keyword_to_codex(monkeypatch, capsys):
    """音声キーワードは解除だけに使い、Codexへ送らない。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: "解除"

    app._voice_turn.process_recording()

    assert app._agent.asked == []
    assert "本人確認しました。" in capsys.readouterr().out


def test_authenticated_recording_reaches_codex(monkeypatch):
    """認証済みの発話はCodexへ送る。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)
    app._auth.verify_keyword("解除")

    app._voice_turn.process_recording()

    assert app._agent.asked == [voice_prompt("こんにちは", has_first_reply=False)]


def test_face_auth_success_unlocks_without_forwarding(monkeypatch, capsys):
    """顔認証で解除できても、その発話自体はエージェントへ渡さない。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": True,
        }
    )
    app = ArgosApp(settings)
    app._face_auth.verify = lambda: type(
        "Result",
        (),
        {"authenticated": True, "message": "顔認証しました。", "score": 0},
    )()

    app._voice_turn.process_recording()

    # ロック中の発話は本人確認用とみなし、解除だけしてLLMへは渡さない
    assert app._agent.asked == []
    assert app._auth.is_authenticated() is True
    assert app._dashboard_state.snapshot()["status"]["code"] == "ready"
    assert "本人確認しました。" in capsys.readouterr().out


def test_locked_silent_short_press_unlocks_via_face_auth(monkeypatch, capsys):
    """ロック中の無言短押し（空文字）でも顔認証で解除を試す。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": True,
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: ""
    app._local_stt.transcribe = lambda _wav: ""
    app._face_auth.verify = lambda: type(
        "Result",
        (),
        {"authenticated": True, "message": "顔認証しました。", "score": 0},
    )()

    app._voice_turn.process_recording()

    assert app._auth.is_authenticated() is True
    assert app._agent.asked == []
    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "ready"
    # 空文字でも「音声を認識できませんでした」通知は出さない
    assert snapshot["notifications"] == []
    assert "本人確認しました。" in capsys.readouterr().out


def test_locked_silent_short_press_face_fail_stays_locked(monkeypatch):
    """ロック中の無言短押しで顔認証も失敗ならロックのまま。失敗回数は増やさない。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": True,
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: ""
    app._local_stt.transcribe = lambda _wav: ""
    app._face_auth.verify = lambda: type(
        "Result",
        (),
        {"authenticated": False, "message": "顔認証に失敗しました。", "score": 99},
    )()

    app._voice_turn.process_recording()

    assert app._auth.is_authenticated() is False
    assert app._agent.asked == []
    # 無言なのでキーワード照合はせず、失敗カウントも増えない
    assert app._auth._failures == 0
    assert app._dashboard_state.snapshot()["status"]["code"] == "locked"


def test_mic_off_ptt_press_wakes_display_only(monkeypatch):
    """マイクOFF中のPTT押下は録音しないが、スクリーンセーバーだけは解除する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_control.set_microphone_enabled(False)
    before = app._dashboard_state.snapshot()["display_activity"]["sequence"]

    app._ptt.press()

    after = app._dashboard_state.snapshot()["display_activity"]["sequence"]
    assert after == before + 1
    assert app._recorder.started is False


def test_locked_ptt_press_always_plays_alert(monkeypatch):
    """ロック中のPTT押下は認証実績が無くてもアラート音を鳴らす。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
        }
    )
    app = ArgosApp(settings)
    calls = []
    app._auth_coord.play_lock_warning = lambda: calls.append(True)
    assert app._auth.has_authenticated_once is False

    app._ptt.press()

    assert calls == [True]


def test_face_auth_failure_falls_back_to_keyword(monkeypatch, capsys):
    """顔認証失敗後も音声キーワードで解除できる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": True,
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: "解除"
    app._face_auth.verify = lambda: type(
        "Result",
        (),
        {"authenticated": False, "message": "顔認証に失敗しました。", "score": 99},
    )()

    app._voice_turn.process_recording()

    assert app._agent.asked == []
    assert "本人確認しました。" in capsys.readouterr().out


def test_auth_keyword_attempt_logs_transcript(monkeypatch, caplog):
    """本人確認キーワード照合時にSTT結果をログへ出す。"""
    _patch_app(monkeypatch)
    caplog.set_level(logging.INFO, logger="argos.core.auth_coordinator")
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": False,
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: "会場"

    app._voice_turn.process_recording()

    assert "本人確認キーワード照合" in caplog.text
    assert "会場" in caplog.text
    assert "音声キーワードが一致しません。" in caplog.text


def test_face_auth_failure_notification_has_image(monkeypatch, tmp_path):
    """顔認証失敗時は撮影画像を通知に付ける。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    latest_path = tmp_path / "camera-latest.jpg"
    captured_path = tmp_path / "auth-face.jpg"
    captured_path.write_bytes(b"jpg")
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_face_enabled": True,
            "camera_snapshot_path": str(latest_path),
        }
    )
    app = ArgosApp(settings)
    app._stt.transcribe = lambda _wav: "違う言葉"
    app._face_auth.verify = lambda: type(
        "Result",
        (),
        {
            "authenticated": False,
            "message": "顔認証に失敗しました。",
            "score": 99,
            "image_path": str(captured_path),
        },
    )()

    app._voice_turn.process_recording()

    snapshot = app._dashboard_state.snapshot()
    face_notice = snapshot["notifications"][0]
    assert face_notice["title"] == "顔認証 エラー"
    assert face_notice["image_url"].startswith("/camera/latest.jpg?t=")
    assert latest_path.read_bytes() == b"jpg"


def test_repeated_auth_failure_dispatches_security_alert(monkeypatch):
    """本人確認失敗がしきい値に達したら警戒アクションを呼ぶ。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda wav: 100)
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("解除"),
            "auth_failure_threshold": 1,
        }
    )
    app = ArgosApp(settings)
    calls = []

    def dispatch(source, message, image_path=""):
        """テスト用の警戒通知を記録する。"""
        calls.append((source, message, image_path))
        return type("Result", (), {"executed": True, "succeeded": True, "message": "ok"})()

    app._security_alert.dispatch = dispatch
    app._stt.transcribe = lambda _wav: "違う言葉"

    app._voice_turn.process_recording()

    assert calls == [("本人確認", "本人確認に複数回失敗しました。", "")]


def test_codex_progress_announcer_speaks_start_and_wait(monkeypatch):
    spoken = []
    monkeypatch.setattr("random.choice", lambda phrases: phrases[0])
    announcer = AgentProgressAnnouncer(
        speak_status=spoken.append,
        timing=ProgressTiming(first_delay_seconds=0.01, interval_seconds=10),
    )

    announcer.start()
    import time

    time.sleep(0.05)
    announcer.stop()

    assert spoken[0] == "わかった。少し待ってね。"
    assert spoken[1] == "ちょっと時間かかってるけど、もう少し待ってね。"


def test_codex_progress_stop_waits_for_current_status(monkeypatch):
    import threading
    import time

    calls = []
    speaking = threading.Event()
    allow_finish = threading.Event()
    monkeypatch.setattr("random.choice", lambda phrases: phrases[0])

    def speak_status(text):
        calls.append(text)
        if len(calls) == 2:
            speaking.set()
            allow_finish.wait(timeout=1)

    announcer = AgentProgressAnnouncer(
        speak_status=speak_status,
        timing=ProgressTiming(first_delay_seconds=0.01, interval_seconds=10),
    )

    announcer.start()
    assert speaking.wait(timeout=1)
    stopper = threading.Thread(target=announcer.stop)
    stopper.start()
    time.sleep(0.03)

    assert stopper.is_alive()
    allow_finish.set()
    stopper.join(timeout=1)
    assert not stopper.is_alive()


def test_codex_progress_can_be_disabled(monkeypatch):
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "agent_progress_voice": False})
    app = ArgosApp(settings)

    assert app._voice_turn.start_agent_progress() is None


def test_ptt_and_status_methods(monkeypatch, capsys):
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._ptt.press()
    app._ptt.cancel()
    app._slot_cycler.next_slot()

    assert app._recorder.started
    assert app._recorder.cancelled
    assert app._audio.cancelled
    worker = app._slot_announcer._worker
    if worker is not None:
        worker.join(timeout=1)
    assert "次に切り替えました" in capsys.readouterr().out


def test_dashboard_cancel_audio_action_invalidates_tts(monkeypatch):
    """ダッシュボードのキャンセル操作で再生と進行中世代を無効化する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    result = app._dashboard_control.handle({"action": "cancel_audio"})

    assert result["microphone_enabled"] is True
    assert app._audio.cancelled


def test_wakeword_listener_starts_when_enabled(monkeypatch):
    """ウェイクワード有効時だけ監視サービスを開始する。"""
    _patch_app(monkeypatch)
    started = []

    class FakeWakeWordListener:
        def __init__(self, audio, detection, callbacks, recording, endpoint):
            self.kwargs = {"audio": audio, "detection": detection, "recording": recording, "endpoint": endpoint}

        def start(self):
            started.append(self.kwargs)

    monkeypatch.setattr("argos.core.wakeword_flow.WakeWordListener", FakeWakeWordListener)
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "wakeword_enabled": True,
            "listen_mode": "vad",
            "wakeword_model_dir": "/tmp/wakeword",
            "wakeword_threshold": 0.6,
            "wakeword_capture_sample_rate": 48000,
            "wakeword_pre_roll_seconds": 2.5,
            "wakeword_min_actual_seconds": 0.3,
            "wakeword_endpoint_mode": "vad",
            "wakeword_vad_model_path": "/tmp/silero.onnx",
            "wakeword_vad_threshold": 0.4,
            "wakeword_vad_start_seconds": 0.24,
            "wakeword_vad_min_silence_seconds": 1.2,
            "wakeword_vad_check_seconds": 0.2,
            "wakeword_score_log_path": "/tmp/argos/wakeword-score.log",
        }
    )
    app = ArgosApp(settings)

    app._wakeword.start(app._audio_input_stream)

    assert started
    audio, detection = started[0]["audio"], started[0]["detection"]
    recording, endpoint = started[0]["recording"], started[0]["endpoint"]
    assert (detection.listen_mode, detection.model_dir, detection.threshold) == ("vad", "/tmp/wakeword", 0.6)
    assert audio.capture_sample_rate == 48000
    assert recording.pre_roll_seconds == 2.5
    assert detection.min_actual_seconds == 0.3
    assert endpoint.mode == "vad"
    assert endpoint.vad_model_path == "/tmp/silero.onnx"
    assert endpoint.vad_threshold == 0.4
    assert endpoint.vad_start_seconds == 0.24
    assert endpoint.vad_min_silence_seconds == 1.2
    assert endpoint.vad_check_seconds == 0.2
    assert detection.score_log_path == "/tmp/argos/wakeword-score.log"


def test_wakeword_recording_reuses_existing_processing(monkeypatch, tmp_path):
    """ウェイクワード後のWAVを通常の文字起こし処理へ渡す。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    app = ArgosApp(_settings())
    handled = []

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda path: "ウェイクワード入力"
    app._voice_turn.handle_text = lambda text: handled.append(text)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["ウェイクワード入力"]
    assert not wav_path.exists()


def test_wakeword_recording_sends_low_rms_to_stt(monkeypatch, tmp_path):
    """ウェイクワード後録音もRMSだけでは破棄しない。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    app = ArgosApp(_settings())
    handled = []

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 69)
    app._transcriber.transcribe_wav = lambda path: "小さい声"
    app._voice_turn.handle_text = lambda text: handled.append(text)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["小さい声"]
    assert not wav_path.exists()


def test_wakeword_recording_strips_leading_wakeword(monkeypatch, tmp_path):
    """ウェイクワード経由のSTT結果だけ先頭の呼びかけを除去する。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    app = ArgosApp(_settings())
    handled = []

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda path: "アルゴス、今日の天気は"
    app._voice_turn.handle_text = lambda text: handled.append(text)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["今日の天気は"]
    assert not wav_path.exists()


def test_wakeword_recording_requires_stt_wakeword_when_enabled(monkeypatch, tmp_path):
    """確かめる設定では、呼びかけの無い誤検知を、読み上げも通知もせずに破棄する。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    settings = Settings(**{**_settings().__dict__, "wakeword_verify": "wakeword"})
    app = ArgosApp(settings)
    handled = []

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda path: "テレビの音です"
    app._voice_turn.handle_text = lambda text: handled.append(text)

    app._wakeword.process_recording(str(wav_path))

    assert handled == []
    assert app._dashboard_state.snapshot()["notifications"] == []
    assert not wav_path.exists()


def test_wakeword_recording_strips_wakeword_before_auth(monkeypatch, tmp_path):
    """本人確認時も先頭のウェイクワードを除去して照合する。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    settings = Settings(
        **{
            **_settings().__dict__,
            "auth_enabled": True,
            "auth_keyword_hash": hash_keyword("唐揚げ"),
        }
    )
    app = ArgosApp(settings)

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda path: "アルゴス、唐揚げ"

    app._wakeword.process_recording(str(wav_path))

    assert app._auth.is_authenticated()
    assert not wav_path.exists()


def _write_wav(path, seconds: float, sample_rate_hz: int = 16000) -> None:
    """無音の16bit monoのWAVを書く。"""
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate_hz)
        writer.writeframes(b"\x00\x00" * round(sample_rate_hz * seconds))


def _verifying_app(monkeypatch, tmp_path, transcript: str, **overrides):
    """呼びかけを確かめる設定で、決まった文字起こしを返す ARGOS を作る。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "wakeword_verify": "wakeword",
            "wakeword_false_positive_dir": str(tmp_path / "candidates"),
            **overrides,
        }
    )
    app = ArgosApp(settings)
    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda _path: transcript
    handled = []
    app._voice_turn.handle_text = lambda text: handled.append(text)
    return app, handled


def test_wakeword_verification_accepts_wakeword_after_prefix(monkeypatch, tmp_path):
    """「ねぇ、アルゴス」のように前に言葉が付いても受け付け、正例の候補を保存する。"""
    app, handled = _verifying_app(monkeypatch, tmp_path, "ねぇ、アルゴス、明日の天気は？")
    listener = _FakeWakeWordListener()
    listener.last_detected_score = 0.37
    app._wakeword.listener = listener
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=5.0)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["明日の天気は？"]
    saved = list((tmp_path / "candidates" / "positive").glob("*/metadata.json"))
    assert len(saved) == 1
    metadata = json.loads(saved[0].read_text(encoding="utf-8"))
    assert metadata["score"] == 0.37
    assert "transcript" not in metadata
    assert not (tmp_path / "candidates" / "hard_negative").exists()


def test_wakeword_verification_skips_positive_capture_when_disabled(monkeypatch, tmp_path):
    """正例の保存を切った設定では、確かめを通っても保存しない。"""
    app, handled = _verifying_app(
        monkeypatch, tmp_path, "アルゴス、電気消して", wakeword_positive_capture=False
    )
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=4.0)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["電気消して"]
    assert not (tmp_path / "candidates").exists()


def test_wakeword_verification_keeps_processing_when_positive_capture_fails(monkeypatch, tmp_path, caplog):
    """正例の候補を保存できなくても、応答は続ける。"""
    app, handled = _verifying_app(monkeypatch, tmp_path, "アルゴス、電気消して")
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"not-a-wav")

    with caplog.at_level(logging.WARNING):
        app._wakeword.process_recording(str(wav_path))

    assert handled == ["電気消して"]
    assert "正例候補を保存できませんでした" in caplog.text


def test_wakeword_only_utterance_notifies_error(monkeypatch, tmp_path):
    """呼びかけしか聞き取れなかったときは、聞き取れなかったことを知らせる。"""
    app, handled = _verifying_app(monkeypatch, tmp_path, "ねぇ、アルゴス")
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")

    app._wakeword.process_recording(str(wav_path))

    assert handled == []
    notifications = app._dashboard_state.snapshot()["notifications"]
    assert notifications[0]["text"] == "呼びかけ以外の音声を認識できませんでした。"
    saved = list((tmp_path / "candidates" / "hard_negative").glob("*/metadata.json"))
    assert json.loads(saved[0].read_text(encoding="utf-8"))["reason"] == "wakeword_only"


class _FakeAddressingJudge:
    """決まった判定を返し、渡された文字起こしを記録する。"""

    def __init__(self, is_addressed):
        self.is_addressed = is_addressed
        self.judged = []

    def judge(self, transcript):
        self.judged.append(transcript)
        return AddressingDecision(self.is_addressed, 12.0, "judged" if self.is_addressed is not None else "timeout")

    def judge_followup(self, previous, transcript):
        self.judged.append((previous, transcript))
        return AddressingDecision(self.is_addressed, 12.0, "judged" if self.is_addressed is not None else "timeout")


def _intent_app(monkeypatch, tmp_path, transcript: str, is_addressed):
    """話しかけを判定する設定で、決まった判定を返す ARGOS を作る。"""
    app, handled = _verifying_app(monkeypatch, tmp_path, transcript, wakeword_verify="intent")
    app._addressing_judge = _FakeAddressingJudge(is_addressed)
    app._wakeword = app._create_wakeword_flow(app._settings)
    app._wakeword.listener = _FakeWakeWordListener()
    app._wakeword.listener.last_detected_score = 0.4
    return app, handled


def test_intent_mode_creates_ollama_judge(monkeypatch):
    """intent のときだけ、設定どおりの判定器を作る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "wakeword_verify": "intent"}))
    assert isinstance(app._addressing_judge, OllamaAddressingJudge)

    app = ArgosApp(Settings(**{**_settings().__dict__, "wakeword_verify": "wakeword"}))
    assert app._addressing_judge is None


def test_intent_mode_accepts_addressed_utterance(monkeypatch, tmp_path):
    """話しかけと判定されたら、呼びかけを除いて処理し、判定には全文を渡す。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "アルゴスってさぁ、今日の予定わかる？", True)
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=4.0)

    app._wakeword.process_recording(str(wav_path))

    assert app._addressing_judge.judged == ["アルゴスってさぁ、今日の予定わかる？"]
    assert handled == ["ってさぁ、今日の予定わかる？"]
    assert len(list((tmp_path / "candidates" / "positive").iterdir())) == 1


def test_intent_mode_ignores_mention_silently_and_keeps_positive(monkeypatch, tmp_path):
    """話題に出しただけなら黙って破棄し、音としては本物の呼びかけなので正例の候補にする。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "アルゴスってさぁ、全然反応しないよね", False)
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=4.0)

    app._wakeword.process_recording(str(wav_path))

    assert handled == []
    assert app._dashboard_state.snapshot()["notifications"] == []
    assert len(list((tmp_path / "candidates" / "positive").iterdir())) == 1
    assert not (tmp_path / "candidates" / "hard_negative").exists()
    assert not wav_path.exists()


def test_intent_mode_falls_back_to_wakeword_check_when_judge_fails(monkeypatch, tmp_path):
    """判定できなかったときは、呼びかけの有無だけで受け付ける。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "ねぇ、アルゴス、電気消して", None)
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=4.0)

    app._wakeword.process_recording(str(wav_path))

    assert handled == ["電気消して"]


def test_intent_mode_skips_judge_without_wakeword(monkeypatch, tmp_path):
    """呼びかけが無ければ、判定に問い合わせずに破棄する。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "テレビの音です", True)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")

    app._wakeword.process_recording(str(wav_path))

    assert handled == []
    assert app._addressing_judge.judged == []


def test_intent_mode_filters_followup_by_previous_turn(monkeypatch, tmp_path):
    """追いかけ受付の発話は、直前のやりとりの続きかで判定し、続きでなければ黙って破棄する。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "ママ、ご飯まだ?", False)
    app._dashboard_state.add_message("user", "今日の天気は?")
    app._dashboard_state.add_message("assistant", "晴れだよ")
    wav_path = tmp_path / "followup.wav"
    wav_path.write_bytes(b"dummy")

    app._wakeword.process_recording(str(wav_path), followup=True)

    assert handled == []
    assert app._addressing_judge.judged == [(ConversationTurn("今日の天気は?", "晴れだよ"), "ママ、ご飯まだ?")]
    assert not (tmp_path / "candidates").exists()

    app._addressing_judge = _FakeAddressingJudge(True)

    app._wakeword = app._create_wakeword_flow(app._settings)
    app._transcriber.transcribe_wav = lambda _path: "明日の天気は?"
    app._wakeword.process_recording(str(wav_path), followup=True)
    assert handled == ["明日の天気は?"]


def test_intent_mode_accepts_followup_without_previous_turn(monkeypatch, tmp_path):
    """直前のやりとりが無ければ、判定せずに受け付ける。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "明日の天気は?", False)
    wav_path = tmp_path / "followup.wav"
    wav_path.write_bytes(b"dummy")

    app._wakeword.process_recording(str(wav_path), followup=True)

    assert handled == ["明日の天気は?"]
    assert app._addressing_judge.judged == []


def test_intent_mode_judges_restored_name_after_near_sound(monkeypatch, tmp_path):
    """聞き違い（マルボス）で呼びかけとみなしたら、正しい名前に直した全文で判定する。"""
    app, handled = _intent_app(monkeypatch, tmp_path, "ねぇ、マルボス、電気消して", True)
    wav_path = tmp_path / "wake.wav"
    _write_wav(wav_path, seconds=4.0)

    app._wakeword.process_recording(str(wav_path))

    assert app._addressing_judge.judged == ["ねぇ、アルゴス、電気消して"]
    assert handled == ["電気消して"]


def test_wakeword_recording_ignores_empty_transcript(monkeypatch, tmp_path):
    """ウェイクワード後の文字起こしが空ならエージェントへ投げない。"""
    _patch_app(monkeypatch)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    app = ArgosApp(_settings())
    handled = []

    monkeypatch.setattr("argos.core.wakeword_flow.check_audio_level", lambda _path: 100)
    app._transcriber.transcribe_wav = lambda path: ""
    app._voice_turn.handle_text = lambda text: handled.append(text)

    app._wakeword.process_recording(str(wav_path))

    assert handled == []
    assert not wav_path.exists()


def test_wakeword_detected_is_ignored_while_ptt_recording(monkeypatch):
    """PTT録音中のウェイクワード検知は二重録音を避けるため無視する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._recorder.recording = True
    app._dashboard_state.set_status("listening", "録音中")

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"


def test_wakeword_detected_is_ignored_while_speaking(monkeypatch):
    """読み上げ中のウェイクワード検知は自己音声の誤検知として無視する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._audio.playing = True
    app._dashboard_state.set_status("speaking", "読み上げ中")

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._dashboard_state.snapshot()["status"]["code"] == "speaking"


def test_wakeword_detected_is_ignored_while_thinking(monkeypatch):
    """考え中のウェイクワード誤検知は処理中のTTSキャンセル世代を進めない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._dashboard_state.set_status("thinking", "考え中")
    generation = app._current_cancel_generation()

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._current_cancel_generation() == generation
    assert app._dashboard_state.snapshot()["status"]["code"] == "thinking"
    assert app._audio.cancelled is False


def test_wakeword_detected_is_ignored_after_tts_cooldown(monkeypatch):
    """読み上げ直後は自己音声対策としてウェイクワードだけ無視する。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_tts_cooldown_seconds": 2.0})
    app = ArgosApp(settings)
    app._speech._mark_tts_finished()

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._dashboard_state.snapshot()["status"]["code"] == "ready"


def test_wakeword_bargein_interrupts_tts(monkeypatch):
    """バージイン有効時は読み上げ中のウェイクワードで録音へ割り込める。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_bargein_enabled": True})
    app = ArgosApp(settings)
    app._audio.playing = True
    app._dashboard_state.set_status("speaking", "読み上げ中")

    accepted = app._wakeword.on_detected()

    assert accepted is True
    assert app._audio.cancelled is True
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"


def test_wakeword_bargein_suppressed_while_speaking_own_wakeword(monkeypatch):
    """バージイン有効でもARGOS自身がウェイクワードを読み上げ中なら割り込まない。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_bargein_enabled": True})
    app = ArgosApp(settings)
    app._audio.playing = True
    app._dashboard_state.set_status("speaking", "読み上げ中")
    app._speech._speaking_wakeword = True

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._audio.cancelled is False
    assert app._dashboard_state.snapshot()["status"]["code"] == "speaking"


def test_wakeword_bargein_ignores_tts_cooldown(monkeypatch):
    """バージイン有効時はTTS直後のクールダウンも無視して受け付ける。"""
    _patch_app(monkeypatch)
    settings = Settings(**{
        **_settings().__dict__,
        "wakeword_bargein_enabled": True,
        "wakeword_tts_cooldown_seconds": 2.0,
    })
    app = ArgosApp(settings)
    app._speech._mark_tts_finished()

    accepted = app._wakeword.on_detected()

    assert accepted is True
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"


def test_wakeword_bargein_disabled_ignores_speech(monkeypatch):
    """バージイン無効(既定)なら読み上げ中のウェイクワードは従来どおり無視する。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._audio.playing = True
    app._dashboard_state.set_status("speaking", "読み上げ中")

    accepted = app._wakeword.on_detected()

    assert accepted is False
    assert app._dashboard_state.snapshot()["status"]["code"] == "speaking"


def test_ptt_still_records_during_wakeword_cooldown(monkeypatch):
    """ウェイクワードのクールダウン中でもPTT録音は開始できる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "wakeword_tts_cooldown_seconds": 2.0})
    app = ArgosApp(settings)
    app._speech._mark_tts_finished()

    app._ptt.press()

    assert app._recorder.started
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"


def test_ptt_release_sets_transcribing_status(monkeypatch):
    """通常状態のPTT解放後は文字起こし中の専用ステータスへ切り替える。"""
    _patch_app(monkeypatch)
    FakeThread.started = []
    monkeypatch.setattr("argos.core.app.threading.Thread", FakeThread)
    app = ArgosApp(_settings())

    app._ptt.press()
    app._ptt.release()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "transcribing"
    assert snapshot["status"]["label"] == "文字起こし中"
    assert FakeThread.started == [(app._voice_turn.process_recording, ())]


def test_ptt_press_extends_wakeword_recording(monkeypatch):
    """ウェイクワード録音中のPTTは別録音を開始せず発話継続扱いにする。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    app._flags.wakeword_recording.set()

    app._ptt.press()

    assert app._flags.ptt_hold.is_set()
    assert not app._recorder.started
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"

    app._ptt.release()

    assert not app._flags.ptt_hold.is_set()
    assert app._worker is None


def test_wakeword_recording_ready_sets_transcribing_status(monkeypatch, tmp_path):
    """ウェイクワード録音完了後も文字起こし中の専用ステータスへ切り替える。"""
    _patch_app(monkeypatch)
    FakeThread.started = []
    monkeypatch.setattr("argos.core.app.threading.Thread", FakeThread)
    wav_path = tmp_path / "wake.wav"
    wav_path.write_bytes(b"dummy")
    app = ArgosApp(_settings())

    app._wakeword.on_recording_ready(str(wav_path))

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "transcribing"
    assert snapshot["status"]["label"] == "文字起こし中"
    [(target, _args)] = FakeThread.started
    assert (target.func, target.args) == (app._wakeword.process_recording, (str(wav_path), False, None))


def test_chunk_contains_wakeword_detects_alias(monkeypatch):
    """読み上げチャンクにウェイクワード別名が含まれれば真を返す。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    assert app._speech._chunk_contains_wakeword("はい、アルゴスです") is True
    assert app._speech._chunk_contains_wakeword("こんにちは、天気は晴れです") is False
    assert app._speech.is_speaking_wakeword() is False


def test_status_message_is_shown_on_lcd(monkeypatch, capsys):
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    shown = []
    app._speech._lcd = type("FakeLcd", (), {"show_text": lambda self, text: shown.append(text)})()

    app._speech.speak_status("表示テスト")

    assert shown == ["表示テスト"]
    assert "表示テスト" in capsys.readouterr().out


def test_busy_button_press_cancels_audio_and_starts_recording(monkeypatch):
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    app._button.mark_busy()
    app._button.handle_press()

    assert app._audio.cancelled
    assert app._recorder.started
    assert app._button.state.value == "listening"
    assert app._dashboard_state.snapshot()["status"]["code"] == "listening"


def test_interrupted_response_does_not_clear_new_recording_status(monkeypatch):
    """読み上げ中にPTT録音へ入った場合、古い処理終了で録音中表示を消さない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())

    def speak_response_stream(_deltas, dashboard_message_id="", slot_key=""):
        app._ptt.press()
        return "応答"

    app._speech.speak_response_stream = speak_response_stream

    app._voice_turn.handle_text("依頼")

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "listening"
    assert snapshot["status"]["label"] == "録音中"
    assert app._recorder.started


def test_stream_response_splits_tts_chunks(monkeypatch):
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)

    response = app._speech.speak_response_stream(["一文目。二文", "目です。\n三文目"])

    assert response == "一文目。二文目です。\n三文目"
    assert app._audio.played == [
        "正規化:一文目。".encode(),
        "正規化:二文目です。".encode(),
        "正規化:三文目".encode(),
    ]
    assert app._dashboard_state.snapshot()["display_activity"]["sequence"] == 3


def test_stream_response_returns_to_thinking_while_waiting_for_next_sentence(monkeypatch):
    """次の文がしばらく来なければ「考え中」に戻り、次の文で「読み上げ中」になる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.speech_controller.SPEAKING_GAP_SECONDS", 0.05)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    statuses = []
    original_set_status = app._dashboard_state.set_status
    monkeypatch.setattr(
        app._dashboard_state,
        "set_status",
        lambda code, label: (statuses.append((code, label)), original_set_status(code, label)),
    )

    def slow_deltas():
        yield "一文目。"
        time.sleep(0.3)
        yield "二文目。"

    app._speech.speak_response_stream(slow_deltas())

    assert ("thinking", "考え中") in statuses
    first_speaking = statuses.index(("speaking", "読み上げ中"))
    thinking = statuses.index(("thinking", "考え中"), first_speaking)
    assert ("speaking", "読み上げ中") in statuses[thinking:]


def test_stream_response_shows_figures_but_does_not_read_them(monkeypatch):
    """図・表・コードは画面へそのまま渡し、読み上げは地の文だけにする。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    message_id = app._dashboard_state.add_message("assistant", "", streaming=True)
    deltas = ["## 構成\n図にしたよ。\n```mer", "maid\ngraph TD\nA-->B\n```\n| a | b |\n|---|---|\n", "**以上**だよ"]

    response = app._speech.speak_response_stream(deltas, dashboard_message_id=message_id)

    assert response == "".join(deltas)
    assert app._dashboard_state.snapshot()["messages"][-1]["text"] == "".join(deltas)
    assert app._audio.played == [
        "正規化:構成".encode(),
        "正規化:図にしたよ。".encode(),
        "正規化:以上だよ".encode(),
    ]


def test_synthesize_response_stream_does_not_read_figures(monkeypatch):
    """遠隔端末向けの合成でも、応答テキストは全文を渡し、音声は地の文だけにする。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    spoken = []
    monkeypatch.setattr(app._speech, "_synthesize_chunk", lambda chunk, _slot_key="": spoken.append(chunk) or b"wav")
    deltas = ["表だよ。\n| a | b |\n", "|---|---|\n```svg\n<svg></svg>\n```\n終わり。次"]

    events = list(app._speech.synthesize_response_stream(deltas))

    assert [value for kind, value in events if kind == "text"] == deltas
    assert spoken == ["表だよ。", "終わり。", "次"]
    assert [kind for kind, _ in events].count("audio") == 3


def test_stream_response_discards_queued_chunks_after_cancel(monkeypatch):
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    played = []

    def cancel_on_first_play(wav):
        played.append(wav)
        app._ptt.cancel()

    app._audio.play_wav = cancel_on_first_play

    response = app._speech.speak_response_stream(["一文目。二文目。三文目。"])

    assert response == "一文目。二文目。三文目。"
    assert played == ["正規化:一文目。".encode()]


def test_cancel_during_stream_keeps_background_slot_response(monkeypatch):
    """スロット切替時の短押しキャンセル後も、元スロットの応答取得は継続する。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)

    def ask_stream(_text):
        yield "前半。"
        app._ptt.cancel()
        app._slot_cycler.next_slot()
        yield "後半。"

    app._agent.ask_stream = ask_stream

    app._voice_turn.handle_text("依頼")

    snapshot = app._dashboard_state.snapshot()
    slots = {slot["name"]: slot for slot in snapshot["slots"]}
    assert slots["作業"]["unread"] is True
    assert app._pending_slot_speech.peek("codex\0作業") == "前半。後半。"
    app._dashboard_state.set_agent("作業", "codex")
    assert [message["text"] for message in app._dashboard_state.snapshot()["messages"]] == ["依頼", "前半。後半。"]


def test_pending_slot_response_uses_chunked_cancelable_tts(monkeypatch):
    """未読応答の読み上げも通常応答と同じチャンク分割TTSを使う。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._pending_slot_speech.put("codex\0作業", "一文目。二文目です。")

    app._pending_responses.start()
    assert app._pending_responses.thread is not None
    app._pending_responses.thread.join(timeout=1)

    assert not app._pending_responses.thread.is_alive()
    assert app._audio.played == [
        "正規化:一文目。".encode(),
        "正規化:二文目です。".encode(),
    ]


def test_stream_response_skips_speech_while_muted(monkeypatch):
    """ミュート中は読み上げずに応答を終え、解除しても前の応答は読まない。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._dashboard_control.set_muted(True)

    assert app._speech.speak_response_stream(["一文目。", "二文目。"]) == "一文目。二文目。"
    app._dashboard_control.set_muted(False)

    assert app._audio.played == []


def test_mute_during_speech_drops_remaining_chunks(monkeypatch):
    """読み上げの途中でミュートしたら、残りの文は読まずに終える。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    original_play = app._audio.play_wav

    def play_then_mute(data: bytes) -> None:
        original_play(data)
        app._speech.set_muted(True)

    app._audio.play_wav = play_then_mute
    app._speech.speak_response_stream(["一文目。", "二文目。"])

    assert app._audio.played == ["正規化:一文目。".encode()]


def test_mute_between_synthesis_and_playback_skips_playback(monkeypatch):
    """音声を作り終えたあと、再生する前にミュートされたら再生しない。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    original_synthesize = app._speech._synthesizer.synthesize

    def synthesize_then_mute(text: str, slot_key: str = "") -> bytes:
        wav_data = original_synthesize(text, slot_key)
        app._speech.set_muted(True)
        return wav_data

    app._speech._synthesizer.synthesize = synthesize_then_mute
    app._speech.speak_response_stream(["一文目。"])

    assert app._audio.played == []


def test_speak_response_plays_normalized_voice(monkeypatch):
    """単発応答を正規化して読み上げる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)

    app._speech.speak_response_stream(["返答"])

    assert app._audio.played == ["正規化:返答".encode()]


def test_speak_response_wakes_dashboard_display(monkeypatch):
    """読み上げ開始時にスクリーンセーバー解除用の表示アクティビティを更新する。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)

    app._speech.speak_response_stream(["返答"])

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["display_activity"]["sequence"] == 1


def test_status_speech_wakes_dashboard_display(monkeypatch):
    """状態通知の読み上げ開始時にも表示アクティビティを更新する。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)

    app._speech.speak_status("確認中")

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["display_activity"]["sequence"] == 1


def test_speak_response_uses_current_slot_voicevox_speaker(monkeypatch):
    """現在スロットに設定したVOICEVOX話者で読み上げる。"""
    _patch_app(monkeypatch)
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "agent_slots": (AgentSlot("作業", "codex", "/tmp", voicevox_speaker=8),),
        }
    )
    app = ArgosApp(settings)

    app._speech.speak_response_stream(["返答"])

    assert app._voicevox.calls == [("正規化:返答", 8)]


def test_speak_response_uses_kokoro_when_voicevox_url_is_empty(monkeypatch):
    """VOICEVOX URLが空ならKokoroで読み上げる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False, "voicevox_url": ""})
    app = ArgosApp(settings)

    app._speech.speak_response_stream(["返答"])

    assert app._audio.played == ["kokoro:正規化:返答".encode()]


def test_speak_response_falls_back_to_kokoro_on_voicevox_error(monkeypatch):
    """VOICEVOX障害時はKokoroで読み上げを継続する。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._voicevox.synthesize = lambda _text, speaker=None: (_ for _ in ()).throw(RuntimeError("接続できません"))

    app._speech.speak_response_stream(["返答"])

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["notifications"][0]["title"] == "VOICEVOX エラー"
    assert app._audio.played == ["kokoro:正規化:返答".encode()]


def test_stream_voicevox_error_is_shown_on_dashboard(monkeypatch):
    """本文読み上げ中のVOICEVOX障害を画面通知で確認できる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._voicevox.synthesize = lambda _text, speaker=None: (_ for _ in ()).throw(RuntimeError("接続できません"))

    app._speech.speak_response_stream(["読み上げ。"])

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "error"
    assert snapshot["notifications"][0]["title"] == "VOICEVOX エラー"


def test_speak_response_audio_error_is_shown_on_dashboard(monkeypatch):
    """音声再生障害を画面通知で確認できる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._audio.play_wav = lambda _wav: (_ for _ in ()).throw(RuntimeError("再生できません"))

    app._speech.speak_response_stream(["返答"])

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["notifications"][0]["title"] == "音声再生 エラー"


def test_status_voicevox_error_is_shown_on_dashboard(monkeypatch):
    """VOICEVOX障害を画面通知で確認できる。"""
    _patch_app(monkeypatch)
    settings = Settings(**{**_settings().__dict__, "dry_run": False})
    app = ArgosApp(settings)
    app._voicevox.synthesize = lambda _text, speaker=None: (_ for _ in ()).throw(RuntimeError("接続できません"))

    app._speech.speak_status("確認中")

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["status"]["code"] == "error"
    assert snapshot["notifications"][0]["title"] == "VOICEVOX エラー"
    assert snapshot["notifications"][0]["text"] == "接続できません"


def test_stt_error_is_shown_on_dashboard(monkeypatch):
    """文字起こし障害を画面通知で確認できる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda _wav: 100)
    app = ArgosApp(_settings())
    app._stt.transcribe = lambda _wav: (_ for _ in ()).throw(RuntimeError("応答なし"))
    app._local_stt.transcribe = lambda _wav: (_ for _ in ()).throw(RuntimeError("ローカル失敗"))

    app._voice_turn.process_recording()

    snapshot = app._dashboard_state.snapshot()
    assert [notification["title"] for notification in snapshot["notifications"]] == [
        "stt-gateway エラー",
        "文字起こし エラー",
    ]
    assert snapshot["notifications"][1]["text"] == "ローカル失敗"


def test_stt_falls_back_to_local_whisper_on_gateway_error(monkeypatch):
    """stt-gateway障害時はfaster-whisperで文字起こしを継続する。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda _wav: 100)
    app = ArgosApp(_settings())
    app._stt.transcribe = lambda _wav: (_ for _ in ()).throw(RuntimeError("応答なし"))

    app._voice_turn.process_recording()

    snapshot = app._dashboard_state.snapshot()
    assert snapshot["notifications"][0]["title"] == "stt-gateway エラー"
    assert app._agent.asked == [voice_prompt("ローカル認識", has_first_reply=False)]


def test_stt_uses_local_whisper_when_gateway_url_is_empty(monkeypatch):
    """STTゲートウェイURLが空ならfaster-whisperで文字起こしする。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.voice_turn.check_audio_level", lambda _wav: 100)
    settings = Settings(**{**_settings().__dict__, "stt_gateway_url": ""})
    app = ArgosApp(settings)

    app._voice_turn.process_recording()

    assert app._agent.asked == [voice_prompt("ローカル認識", has_first_reply=False)]


def test_tts_cache_integration(monkeypatch):
    """TTSキャッシュ有効時、同じ短文の2回目の合成はキャッシュを使う。"""
    import tempfile

    _patch_app(monkeypatch)
    with tempfile.TemporaryDirectory() as tmpdir:
        settings = Settings(
            **{
                **_settings().__dict__,
                "tts_cache_enabled": True,
                "tts_cache_dir": tmpdir,
                "tts_cache_max_chars": 30,
            }
        )
        app = ArgosApp(settings)

        text = "キャッシュテスト"
        wav_data_1 = app._speech._synthesizer.synthesize(text)
        assert wav_data_1 == text.encode()
        assert len(app._voicevox.calls) == 1
        assert app._voicevox.calls[0] == (text, 2)

        wav_data_2 = app._speech._synthesizer.synthesize(text)
        assert wav_data_2 == wav_data_1
        assert len(app._voicevox.calls) == 1


class FakeYieldAudio(FakeAudio):
    """保留・再開の呼び出しを記録する再生装置。"""

    def __init__(self, *args, **kwargs):
        """保留の記録を初期化する。"""
        super().__init__(*args, **kwargs)
        self.events = []
        self.max_hold = None

    def hold(self):
        """保留を記録する。"""
        self.events.append("hold")

    def release(self):
        """再開を記録する。"""
        self.events.append("release")

    def set_max_hold_seconds(self, seconds):
        """上限秒数を記録する。"""
        self.max_hold = seconds


def test_app_yields_speech_to_configured_apps(monkeypatch):
    """設定したアプリの再生を検知したら、ARGOSの発話を保留・再開する仕組みを組み込む。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.AudioPlayer", FakeYieldAudio)
    settings = Settings(
        **{**_settings().__dict__, "dry_run": False, "audio_yield_to_apps": ("Waydroid",), "audio_yield_max_hold_seconds": 12.0}
    )

    app = ArgosApp(settings)

    assert app._audio_priority is not None
    assert app._audio.max_hold == 12.0
    app._audio_priority.handle({"id": 1, "info": {"props": {"media.class": "Stream/Output/Audio", "application.name": "Waydroid"}, "state": "running"}})
    app._audio_priority.handle({"id": 1, "info": None})
    app._audio_priority.stop()
    assert app._audio.events == ["hold", "release"]


def test_app_does_not_watch_by_default_or_in_dry_run(monkeypatch):
    """既定と、dry-run(テキスト入力)では、他アプリの監視を組み込まない。"""
    _patch_app(monkeypatch)
    assert ArgosApp(_settings())._audio_priority is None
    dry = Settings(**{**_settings().__dict__, "audio_yield_to_apps": ("Waydroid",)})
    assert ArgosApp(dry)._audio_priority is None


class UnavailableLocalStt:
    """ローカルの文字起こしが未導入の状態を模した代役。"""

    available = False

    def __init__(self, *args):
        """引数を受け取るだけ。"""

    def transcribe(self, wav):
        """呼ばれたら失敗する（試さずに飛ばすはず）。"""
        raise AssertionError("未導入のローカル文字起こしを呼んではいけません")


class UnavailableKokoro:
    """Kokoroが未導入の状態を模した代役。"""

    available = False

    def __init__(self, *args):
        """引数を受け取るだけ。"""

    def synthesize(self, text):
        """呼ばれたら失敗する（試さずに飛ばすはず）。"""
        raise AssertionError("未導入のKokoroを呼んではいけません")


def _failing(message):
    """指定の文言で失敗する関数を返す。"""

    def fail(*args, **kwargs):
        """失敗する。"""
        raise RuntimeError(message)

    return fail


def _titles(app):
    """ダッシュボードの通知の題名を、古い順に返す。"""
    return [notice["title"] for notice in app._dashboard_state.snapshot()["notifications"]]


def test_tts_reports_one_clear_error_when_kokoro_is_not_installed(monkeypatch):
    """VOICEVOXが失敗し、Kokoroも未導入なら、試さずに、1つのエラーにまとめる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.KokoroClient", UnavailableKokoro)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._voicevox.synthesize = _failing("接続できません")

    with pytest.raises(RuntimeError, match="Kokoroも未導入"):
        app._speech._synthesizer.synthesize("返答")

    notices = app._dashboard_state.snapshot()["notifications"]
    assert [notice["title"] for notice in notices] == ["音声合成 エラー"]
    assert notices[0]["priority"] == "high" and "接続できません" in notices[0]["text"]


def test_tts_without_voicevox_and_kokoro_reports_unconfigured(monkeypatch):
    """VOICEVOXが未設定でKokoroも未導入なら、その旨を1つのエラーにする。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.KokoroClient", UnavailableKokoro)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "voicevox_url": ""}))

    with pytest.raises(RuntimeError):
        app._speech._synthesizer.synthesize("返答")

    assert "VOICEVOXが未設定" in app._dashboard_state.snapshot()["notifications"][0]["text"]


def test_tts_reports_kokoro_failure_as_synthesis_error(monkeypatch):
    """Kokoroが入っていて失敗したときは、音声合成のエラーとして知らせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "voicevox_url": ""}))
    app._kokoro.synthesize = _failing("生成に失敗")

    with pytest.raises(RuntimeError, match="生成に失敗"):
        app._speech._synthesizer.synthesize("返答")

    assert _titles(app) == ["音声合成 エラー"]


def test_notice_synthesis_does_not_report_errors_or_loop(monkeypatch):
    """通知の読み上げ用の合成は、失敗してもエラー通知を出さない（通知が通知を呼ぶ循環を防ぐ）。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.KokoroClient", UnavailableKokoro)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._voicevox.synthesize = _failing("接続できません")

    with pytest.raises(RuntimeError):
        app._speech.synthesize_for_notice("声", 3)

    assert _titles(app) == []


def test_notice_synthesis_uses_the_given_speaker(monkeypatch):
    """通知の読み上げ用の合成は、指定した話者IDで作る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))

    app._speech.synthesize_for_notice("声", 7)

    assert app._voicevox.calls[-1] == ("声", 7)
    assert isinstance(app._speech.current_speaker_id(), int)
    assert app._speech.known_speaker_ids() >= {app._settings.voicevox_speaker}


def test_transcribe_skips_missing_local_and_raises_one_clear_error(monkeypatch):
    """stt-gatewayが失敗し、faster-whisperが未導入なら、試さずに、理由をまとめたエラーにする。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.FasterWhisperClient", UnavailableLocalStt)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "stt_gateway_url": "http://stt"}))
    app._stt.transcribe = _failing("接続できません")

    with pytest.raises(RuntimeError, match="faster-whisperも未導入"):
        app._transcriber.transcribe_wav("a.wav")

    assert _titles(app) == []


def test_transcribe_without_gateway_and_local_reports_unconfigured(monkeypatch):
    """stt-gatewayが未設定でローカルも未導入なら、その旨を知らせる。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app_components.FasterWhisperClient", UnavailableLocalStt)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "stt_gateway_url": ""}))

    with pytest.raises(RuntimeError, match="stt-gatewayが未設定"):
        app._transcriber.transcribe_wav("a.wav")


def test_transcribe_falls_back_to_local_and_reports_gateway_error(monkeypatch):
    """ローカルが使えるなら、stt-gatewayの失敗を知らせて、ローカルで続ける。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False, "stt_gateway_url": "http://stt"}))
    app._stt.transcribe = _failing("接続できません")

    assert app._transcriber.transcribe_wav("a.wav") == "ローカル認識"
    assert _titles(app) == ["stt-gateway エラー"]


def test_notice_speaker_is_registered_and_gets_notifications(monkeypatch):
    """ダッシュボードに通知が追加されたら、読み上げの順番待ちに入る（対象外は入らない）。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    assert app._notice_speaker.enabled

    app._dashboard_state.add_notification("音声入力", "開始", source="ARGOS")
    assert app._notice_speaker._queue.qsize() == 0
    app._dashboard_state.add_notification("会議", "3時から", source="Slack")
    app._dashboard_state.add_error_notification("文字起こし", "生のエラー文")
    app._dashboard_state.add_error_notification("VOICEVOX", "代替で続く失敗")

    texts = [plan.text for plan in list(app._notice_speaker._queue.queue)]
    assert len(texts) == 2 and texts[0].startswith("Slackから通知だよ。") and texts[1] == "音声を認識できなかったよ。"


def test_response_ready_notice_of_another_slot_is_spoken(monkeypatch):
    """別のスロットで応答が終わった通知（ARGOS自身の通知）は、声でも知らせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))

    app._dashboard_state.add_notification("Claude 応答完了", "スロットを切り替えると読み上げます。", source="ARGOS")

    assert [plan.text for plan in list(app._notice_speaker._queue.queue)] == ["Claudeの応答が終わったよ。"]


def test_notice_speaker_is_disabled_in_dry_run_and_by_setting(monkeypatch):
    """dry-runと、設定で無効にしたときは、読み上げない。"""
    _patch_app(monkeypatch)
    assert ArgosApp(_settings())._notice_speaker.enabled is False
    off = Settings(**{**_settings().__dict__, "dry_run": False, "notice_speak_enabled": False})
    app = ArgosApp(off)
    app._dashboard_state.add_notification("会議", "3時から", source="Slack")
    assert app._notice_speaker.enabled is False and app._notice_speaker._queue.qsize() == 0


def test_android_notice_watcher_is_built_from_settings(monkeypatch):
    """Androidの通知の見張りは、設定とdry-runに従って作られ、見つけた通知は読み上げの順番待ちに入る。"""
    _patch_app(monkeypatch)
    assert ArgosApp(_settings())._android_notice.enabled is False
    settings = Settings(
        **{
            **_settings().__dict__,
            "dry_run": False,
            "android_notice_enabled": True,
            "android_notice_apps_json": '[{"package": "jp.naver.line.android", "name": "LINE"}]',
            "android_notice_mute_json": '[{"conversation": "家族"}]',
            "android_notice_ollama_url": "http://ollama.example:11434",
        }
    )
    app = ArgosApp(settings)
    watcher = app._android_notice
    assert watcher.enabled
    assert list(watcher._apps) == ["jp.naver.line.android"]
    assert watcher._mute_rules[0].conversation == "家族"
    assert watcher._summarize is not None

    app._post_android_notice(
        {"title": "#雑談: 花子", "text": "長い本文", "source": "LINE", "speech_title": "雑談、花子から", "speech_text": "要約"}
    )
    assert [plan.text for plan in list(app._notice_speaker._queue.queue)] == ["LINEから通知だよ。雑談、花子から。要約。"]


def test_android_notice_without_ollama_does_not_summarize(monkeypatch):
    """OllamaのURLがなければ、要約しない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "android_notice_enabled": True}))
    assert app._android_notice._summarize is None


def test_completion_pending_only_for_unread_other_slot(monkeypatch):
    """完了通知は、今のスロットでなく、未読の応答が残っているスロットのときだけ読む。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    current = app._agent.current_name
    app._dashboard_state.set_slot_unread("別スロット", "claude", True)
    assert app._is_completion_pending("別スロット") is True
    app._dashboard_state.set_slot_unread("別スロット", "claude", False)
    assert app._is_completion_pending("別スロット") is False
    app._dashboard_state.set_slot_unread(current, app._agent.current_provider, True)
    assert app._is_completion_pending(current) is False
    assert app._notice_speaker._is_completion_pending == app._is_completion_pending


def test_speech_busy_reflects_playback_and_status(monkeypatch):
    """再生中、または発話・録音・文字起こしの状態のあいだは、通知の読み上げを待たせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    assert app._is_speech_busy() is False
    app._audio.playing = True
    assert app._is_speech_busy() is True
    app._audio.playing = False
    app._dashboard_state.set_status("listening", "録音中")
    assert app._is_speech_busy() is True


def test_speech_activity_is_counted_while_a_response_is_being_spoken(monkeypatch):
    """応答を読み上げている間は、画面の状態表示によらず、話している最中として数える。終わったら、例外でも戻る。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    assert app._speech.is_active() is False
    seen = []

    def deltas():
        """読み上げの途中で、話している最中かを記録する。"""
        seen.append(app._speech.is_active())
        yield "返答。"
        seen.append(app._speech.is_active())

    app._speech.speak_response_stream(deltas())
    assert seen == [True, True] and app._speech.is_active() is False

    def broken():
        """途中で失敗する応答。"""
        yield "返答。"
        raise RuntimeError("失敗")

    with pytest.raises(RuntimeError):
        app._speech.speak_response_stream(broken())
    assert app._speech.is_active() is False


def test_speech_activity_is_counted_while_a_status_is_being_spoken(monkeypatch):
    """状態案内を読み上げている間も、話している最中として数える。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    seen = []
    app._audio.play_wav = lambda wav: seen.append(app._speech.is_active())

    app._speech.speak_status("処理中だよ")

    assert seen == [True] and app._speech.is_active() is False


def test_notice_audio_uses_echo_defense_and_reports_interruption(monkeypatch):
    """通知の声も、自分の声をマイクが拾わない対策（ウェイクワードの抑止と、終了後の一定時間の抑制）を行う。中断はFalseで知らせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    flags = []

    def play(wav):
        """再生中の、ウェイクワード抑止の状態を記録する。"""
        flags.append(app._speech.is_speaking_wakeword())
        return False if wav == b"cut" else None

    app._audio.play_wav = play
    assert app._speech.is_tts_cooldown_active() is False

    assert app._speech.play_notice_audio(b"voice", "アルゴスから通知だよ。") is True
    assert flags == [True] and app._speech.is_speaking_wakeword() is False
    assert app._speech.play_notice_audio(b"voice", "Slackから通知だよ。") is True
    assert flags[-1] is False
    assert app._speech.play_notice_audio(b"cut", "") is False
    assert app._speech.is_tts_cooldown_active() is True


@pytest.mark.parametrize("status", ["speaking", "listening", "auth_listening", "authenticating", "transcribing", "followup"])
def test_notice_waits_while_user_or_argos_is_talking(monkeypatch, status):
    """録音・文字起こし・継続受付・本人確認・発話の最中は、通知の読み上げを待たせる（考え中は待たせない）。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._dashboard_state.set_status(status, "状態")
    assert app._is_speech_busy() is True and app._is_conversation_active() is True


def test_completion_notice_also_waits_while_the_agent_is_thinking(monkeypatch):
    """完了通知は、いまの会話が終わるまで待つため、エージェントが考え中の無音の間も待つ。通常の通知は待たない。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._dashboard_state.set_status("thinking", "考え中")
    assert app._is_speech_busy() is False and app._is_conversation_active() is True
    app._dashboard_state.set_status("ready", "待機中")
    assert app._is_speech_busy() is False and app._is_conversation_active() is False


def test_notice_waits_while_a_response_is_spoken_even_if_status_shows_ready(monkeypatch):
    """別スロットの処理が状態表示を「待機中」に戻しても、応答の読み上げ中は、通知を待たせる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    app._dashboard_state.set_status("ready", "待機中")
    with app._speech._speaking_activity():
        assert app._is_speech_busy() is True and app._is_conversation_active() is True
    assert app._is_speech_busy() is False


def test_notice_speaker_is_wired_with_conversation_and_echo_aware_playback(monkeypatch):
    """通知の読み上げは、会話の状態と、鳴らす先を選んだうえで自分の声への対策つきの再生を使う。"""
    _patch_app(monkeypatch)
    app = ArgosApp(Settings(**{**_settings().__dict__, "dry_run": False}))
    assert app._notice_speaker._is_conversation_active == app._is_conversation_active
    assert app._notice_speaker._play == app._pending_responses.play_notice


def test_profiles_override_legacy_knob_and_preserve_other_id(monkeypatch):
    """旧ノブ設定は共通設定へ移し、明示設定と重複させない。"""
    from argos.config.input_profiles import parse_profiles

    _patch_app(monkeypatch)
    explicit = parse_profiles('[{"id":"1:2","preset":"media_ptt"}]')
    for legacy, expected in [("1:2", 1), ("3:4", 2)]:
        app = ArgosApp(Settings(**{**_settings().__dict__, "ptt_devices": explicit, "ptt_knob_device": legacy}))
        assert len(app._input_profiles) == expected


def test_profile_callbacks_and_recording_ownership(monkeypatch):
    """全操作を共通処理へ渡し、他の機器が始めた録音は止めない。"""
    from argos.config.input_profiles import parse_profiles

    _patch_app(monkeypatch)
    profiles = parse_profiles('[{"id":"1:2","preset":"media_knob"},{"id":"3:4","preset":"media_ptt"}]')
    captured, calls = [], []
    class FakeProfileInput:
        """入力機器の監視の代わり。受け取った引数を記録し、start では何もしない。"""

        def __init__(self, *args):
            captured.append(args)

        def start(self):
            """監視を始める（何もしない）。"""

    monkeypatch.setattr("argos.core.input_handlers.ProfileInput", FakeProfileInput)
    app = ArgosApp(Settings(**{**_settings().__dict__, "ptt_devices": profiles}))
    app._profile_inputs.start(app._input_profiles, app._shutdown)
    first, second = captured
    assert first[0].id == "0001:0002" and second[0].id == "0003:0004"
    first[1]("record_toggle", 1, 5)
    assert app._input_owner.identity == "0001:0002" and app._recorder.is_recording
    second[1]("record_toggle", 1, 5)
    second[2]()
    assert app._recorder.is_recording
    first[2]()
    assert not app._recorder.is_recording
    actions = app._profile_inputs._actions
    monkeypatch.setattr(app._profile_inputs, "_actions", dataclasses_replace(actions, release=lambda: calls.append("release")))
    first[1]("record_toggle", 1, 5)
    first[1]("record_toggle", 1, 5)
    assert calls == ["release"]
    app._recorder.cancel()
    app._dashboard_control.set_microphone_enabled(False)
    app._profile_inputs.record("0001:0002", is_pressed=True)
    assert app._input_owner.identity is None
    monkeypatch.setattr(app._profile_inputs, "_actions", dataclasses_replace(
        actions,
        change_volume=lambda amount: calls.append(amount),
        next_slot=lambda: calls.append("next"),
        previous_slot=lambda: calls.append("previous"),
        cancel=lambda: calls.append("cancel"),
    ))
    for action in ("volume_up", "volume_down", "slot_next", "slot_previous", "cancel", "none"):
        first[1](action, 1, 3)
    assert calls[1:] == [3, -3, "next", "previous", "cancel"]
    button = app._profile_inputs._buttons["0003:0004"]
    monkeypatch.setattr(button, "handle_press", lambda: calls.append("press"))
    monkeypatch.setattr(button, "handle_release", lambda: calls.append("release"))
    second[1]("ptt", 1, 5)
    second[1]("ptt", 0, 5)
    assert calls[-2:] == ["press", "release"]


def test_knob_volume_updates_dashboard_and_saves_once(monkeypatch):
    """回転で音量を変えて表示へ反映し、保存は回し終わりの1回にまとめる。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    saved = []
    monkeypatch.setattr(app._volume_saver, "_save", lambda: saved.append(app._audio.volume))
    app._audio.set_volume(50)

    app._on_knob_volume(5)
    app._on_knob_volume(5)
    app._on_knob_volume(-5)
    timer = app._volume_saver._timer
    timer.join(3)

    assert app._audio.volume == 55
    assert app._dashboard_state.snapshot()["audio"]["volume"] == 55
    assert saved == [55]


def test_stop_components_flushes_pending_volume_save(monkeypatch):
    """保存待ちの音量があれば、終了時に書き込む。"""
    _patch_app(monkeypatch)
    app = ArgosApp(_settings())
    saved = []
    monkeypatch.setattr(app._volume_saver, "_save", lambda: saved.append(app._audio.volume))
    app._on_knob_volume(5)

    app._stop_components()

    assert saved == [app._audio.volume]
    assert not app._volume_saver.is_pending
