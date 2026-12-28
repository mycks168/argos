"""ウェイクワードの流れの、分岐ごとのテスト。"""

from __future__ import annotations

import threading
from dataclasses import replace as dataclasses_replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from test_app import _settings

from argos.core import wakeword_acceptance, wakeword_flow
from argos.core.mothership_calls import MothershipCalls
from argos.core.utterance_flags import UtteranceFlags
from argos.core.wakeword_flow import WakewordFlow, WakewordHooks, WakewordParts
from argos.services.dashboard.state import DashboardState


def _flow(*, settings=None, is_locked=False, judge=None, transcribe=None, playing=False, speaking_wakeword=False):
    """部品を偽物にしたウェイクワードの流れと、呼び出しの記録を返す。"""
    settings = settings or dataclasses_replace(_settings(), dry_run=False, wakeword_enabled=True)
    dashboard = DashboardState()
    status = Mock()
    status.current_generation.return_value = 7
    speech = Mock()
    speech.is_speaking_wakeword.return_value = speaking_wakeword
    speech.is_tts_cooldown_active.return_value = False
    parts = WakewordParts(
        dashboard=dashboard,
        status=status,
        speech=speech,
        audio=SimpleNamespace(is_playing=playing),
        recorder=SimpleNamespace(is_recording=False),
        speech_route=Mock(),
        auth=Mock(),
        judge=judge,
        calls=MothershipCalls(),
    )
    hooks = WakewordHooks(
        is_microphone_enabled=lambda: True,
        is_auth_locked=lambda: is_locked,
        cancel_active_audio=lambda: 1,
        open_utterance_stream=Mock(),
        take_utterance_stream=lambda: None,
        on_recording_audio=None,
        transcribe=transcribe or (lambda wav, stream: "アルゴス、天気は"),
        handle_transcript=Mock(),
        greet=Mock(),
        report_error=Mock(),
        remove_recording_file=Mock(),
        save_stream_debug=Mock(),
        set_ready_or_locked=Mock(),
        start_worker=Mock(),
    )
    flow = WakewordFlow(settings, parts, hooks, UtteranceFlags(), threading.Event())
    return flow, parts, hooks


@pytest.fixture(autouse=True)
def _quiet_level(monkeypatch):
    """録音の音量の測定を、決まった値にする。"""
    monkeypatch.setattr(wakeword_flow, "check_audio_level", lambda wav: 100.0)


def test_start_reports_listener_failure(monkeypatch):
    """監視を始められなければ、知らせて続ける。"""

    def broken(*_arguments):
        """監視の作成の失敗を再現する。"""
        raise OSError("mic")

    monkeypatch.setattr(wakeword_flow, "WakeWordListener", broken)
    flow, _parts, hooks = _flow()

    flow.start(None)

    hooks.report_error.assert_called_once()


def test_stop_and_disarm_reach_listener():
    """監視があれば、止める・追いかけ受付を閉じるを伝える。無ければ何もしない。"""
    flow, _parts, _hooks = _flow()
    flow.stop()
    flow.disarm_followup()
    flow.listener = Mock()

    flow.stop()
    flow.disarm_followup()

    flow.listener.stop.assert_called_once()
    flow.listener.disarm_followup.assert_called_once()


def test_detection_is_ignored_after_shutdown():
    """終了の合図のあとは検知を受け付けない。"""
    flow, _parts, _hooks = _flow()
    flow._shutdown.set()

    assert flow.on_detected() is False


def test_detection_is_ignored_while_playing_without_bargein():
    """バージインを使わないなら、再生中は検知を受け付けない。"""
    flow, parts, _hooks = _flow(playing=True)
    parts.dashboard.set_status("ready", "待機中")

    assert flow.on_detected() is False


def test_followup_expired_after_shutdown_does_nothing():
    """終了の合図のあとは、追いかけ受付の締め切りで表示を変えない。"""
    flow, parts, hooks = _flow()
    parts.dashboard.set_status("followup", "継続受付中")
    flow._shutdown.set()

    flow.on_followup_expired()

    hooks.set_ready_or_locked.assert_not_called()


@pytest.mark.parametrize("blocker", ["shutdown", "locked", "recording"])
def test_followup_window_stays_closed(blocker):
    """終了・ロック中・次の録音中なら、追いかけ受付の窓を開かない。"""
    settings = dataclasses_replace(_settings(), dry_run=False, wakeword_followup_seconds=5.0)
    flow, parts, _hooks = _flow(settings=settings, is_locked=blocker == "locked")
    flow.listener = Mock()
    if blocker == "shutdown":
        flow._shutdown.set()
    if blocker == "recording":
        flow._flags.wakeword_recording.set()

    flow.arm_followup()

    flow.listener.arm_followup.assert_not_called()


def test_processing_failure_is_reported_and_spoken(monkeypatch):
    """処理の途中で失敗したら、知らせて読み上げ、印を下ろす。"""

    def broken(wav):
        """音量の測定の失敗を再現する。"""
        raise OSError("wav")

    monkeypatch.setattr(wakeword_flow, "check_audio_level", broken)
    flow, parts, hooks = _flow()
    flow._flags.wakeword_recording.set()

    flow.process_recording("/tmp/w.wav")

    hooks.report_error.assert_called_once()
    parts.speech.speak_status.assert_called_once()
    assert not flow._flags.wakeword_recording.is_set()


def test_transcription_failure_is_reported():
    """文字起こしに失敗したら知らせ、会話へは渡さない。"""

    def broken(wav, stream):
        """文字起こしの失敗を再現する。"""
        raise OSError("stt")

    flow, _parts, hooks = _flow(transcribe=broken)

    flow.process_recording("/tmp/w.wav")

    hooks.report_error.assert_called_once()
    hooks.handle_transcript.assert_not_called()


def test_empty_transcript_while_locked_tries_face_auth():
    """ロック中に無言なら、顔認証で解除を試す。"""
    flow, parts, hooks = _flow(is_locked=True, transcribe=lambda wav, stream: "")

    flow.process_recording("/tmp/w.wav")

    parts.auth.ensure_authenticated.assert_called_once_with("", 7)
    hooks.handle_transcript.assert_not_called()


def test_empty_followup_ends_without_notification():
    """継続受付の空結果は会話を送らず、受付を開き直さない。"""
    flow, parts, hooks = _flow(transcribe=lambda wav, stream: "")
    with patch.object(flow, "arm_followup") as rearm, patch.object(
        parts.dashboard, "add_error_notification",
    ) as notify:
        flow.process_recording("/tmp/w.wav", followup=True)
        rearm.assert_not_called()
        notify.assert_not_called()
    parts.status.finish.assert_called_once_with(7)
    hooks.handle_transcript.assert_not_called()


def test_judges_accept_when_no_judge_or_no_previous_turn():
    """判定器が無い、または直前のやりとりが無いときは受け付ける。"""
    flow, _parts, _hooks = _flow()
    assert flow.acceptance.is_addressed("こんにちは")
    assert flow.acceptance.continues_conversation("それで")

    judged, _parts, _hooks = _flow(judge=Mock())
    assert judged.acceptance.continues_conversation("それで")


def test_captures_are_skipped_when_disabled(monkeypatch):
    """正例・誤検知の保存が無効なら、保存しない。"""
    save = Mock()
    monkeypatch.setattr(wakeword_acceptance, "save_positive_candidate", save)
    monkeypatch.setattr(wakeword_acceptance, "save_false_positive_candidate", save)
    settings = dataclasses_replace(
        _settings(), dry_run=False, wakeword_positive_capture=False, wakeword_false_positive_capture=False
    )
    flow, _parts, _hooks = _flow(settings=settings)

    flow.acceptance.save_positive("/tmp/w.wav")
    flow.acceptance.save_false_positive("/tmp/w.wav", "stt_empty", 1.0)

    save.assert_not_called()


def test_heard_call_takes_priority_over_the_terminal():
    """母艦が聞き取った呼びかけは、同じ呼びかけの端末の発話より優先する。"""
    flow, parts, _hooks = _flow()
    parts.dashboard.set_status("ready", "待機中")
    started_at = parts.calls.now()

    assert flow.on_detected() is True
    assert parts.calls.overlaps(started_at)
    flow.on_recording_ready("/tmp/w.wav")
    flow.process_recording("/tmp/w.wav")

    assert parts.calls.supersedes(started_at) is True


@pytest.mark.parametrize("failure", ["empty", "wakeword_only", "stt", "level", "mic_off"])
def test_unheard_call_is_left_to_the_terminal(monkeypatch, failure):
    """母艦が聞き取れなかった呼びかけは、端末に任せる。"""

    def broken(*_arguments):
        """処理の失敗を再現する。"""
        raise OSError(failure)

    if failure == "level":
        monkeypatch.setattr(wakeword_flow, "check_audio_level", broken)
    flow, parts, hooks = _flow(transcribe={"empty": lambda wav, stream: "", "wakeword_only": lambda wav, stream: "アルゴス。", "stt": broken}.get(failure))
    parts.dashboard.set_status("ready", "待機中")
    started_at = parts.calls.now()
    flow.on_detected()

    if failure == "mic_off":
        flow._hooks = dataclasses_replace(hooks, is_microphone_enabled=lambda: False)
        flow.on_recording_ready("/tmp/w.wav")
    else:
        flow.on_recording_ready("/tmp/w.wav")
        flow.process_recording("/tmp/w.wav")

    assert parts.calls.supersedes(started_at) is False


def test_call_not_accepted_by_the_mothership_is_left_to_the_terminal():
    """考え中で母艦が受け付けなかった呼びかけは、待たずに端末に任せる。"""
    flow, parts, _hooks = _flow()
    parts.dashboard.set_status("thinking", "考え中")
    started_at = parts.calls.now()

    assert flow.on_detected() is False

    assert parts.calls.overlaps(started_at) is False


@pytest.mark.parametrize(
    ("transcript", "followup"),
    [("アルゴスって便利だよね", False), ("テレビの音です", False), ("アルゴス", True)],
)
def test_utterance_discarded_by_the_mothership_is_not_answered_by_the_terminal(transcript, followup):
    """話しかけではない・呼びかけが無いと母艦が判断して捨てた発話には、端末にも答えさせない。"""
    settings = dataclasses_replace(_settings(), dry_run=False, wakeword_enabled=True, wakeword_verify="intent")
    judge = Mock()
    judge.judge.return_value = SimpleNamespace(is_addressed=False, reason="judged", elapsed_ms=1.0)
    judge.judge_followup.return_value = judge.judge.return_value
    flow, parts, hooks = _flow(settings=settings, judge=judge, transcribe=lambda wav, stream: transcript)
    parts.dashboard.add_message("user", "天気は")
    parts.dashboard.add_message("assistant", "晴れです")
    parts.dashboard.set_status("followup" if followup else "ready", "")
    started_at = parts.calls.now()

    assert flow.on_detected(followup) is True
    flow.on_recording_ready("/tmp/w.wav", followup)
    flow.process_recording("/tmp/w.wav", followup)

    hooks.handle_transcript.assert_not_called()
    assert parts.calls.supersedes(started_at) is True
