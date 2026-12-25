import pytest

from argos.config.double_click import DoubleClickTiming
from argos.hardware.button import ButtonPtt, PttHandlers, PttState


class FakeTimer:
    """テスト内で任意のタイミングで発火できるタイマー。"""

    timers = []

    def __init__(self, _interval, callback):
        """コールバックを保存し、明示的な発火まで実行しない。"""
        self.callback = callback
        self.cancelled = False
        FakeTimer.timers.append(self)

    def start(self):
        """実タイマーのstart互換メソッド。"""
        return None

    def cancel(self):
        """タイマーをキャンセル済みにする。"""
        self.cancelled = True

    def fire(self):
        """キャンセルされていなければ保存したコールバックを実行する。"""
        if not self.cancelled:
            self.callback()


def _recording_handlers(events):
    """押下の結果を events へ記録する通知先を作る。"""
    return PttHandlers(
        on_press=lambda: events.append("press"),
        on_release=lambda: events.append("release"),
        on_double_click=lambda: events.append("double"),
        on_cancel=lambda: events.append("cancel"),
    )


def _record_events(events, timing=None):
    """押下の結果を events へ記録するボタンを作る。"""
    return ButtonPtt(_recording_handlers(events), timing=timing)


def test_long_press_calls_release(monkeypatch):
    events = []
    times = iter([10.0, 11.0])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.handle_press()
    button.handle_release()

    assert events == ["press", "release"]
    assert button.state == PttState.BUSY


def test_double_click_switches_without_recording(monkeypatch):
    events = []
    times = iter([1.00, 1.10, 1.30, 1.40])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.handle_press()
    button.handle_release()
    button.handle_press()
    button.handle_release()

    assert events == ["press", "cancel", "press", "cancel", "double"]
    assert button.state == PttState.IDLE


def test_short_press_cancels_recording(monkeypatch):
    events = []
    times = iter([1.00, 1.10])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.handle_press()
    button.handle_release()

    assert events == ["press", "cancel"]
    assert button.state == PttState.IDLE


def test_disconnect_cancels_active_press_and_resets_state():
    """接続断後は録音を破棄し、次の押下を受けられる。"""
    events = []
    button = ButtonPtt(_recording_handlers(events))

    button.handle_press()
    button.cancel()
    button.handle_press()

    assert events == ["press", "cancel", "press"]
    assert button.state == PttState.LISTENING


def test_short_press_can_be_recorded_when_requested(monkeypatch):
    """本人確認中などは短い押下でも録音として処理できる。"""
    events = []
    times = iter([1.00, 1.10])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    FakeTimer.timers = []
    monkeypatch.setattr("argos.hardware.button.Timer", FakeTimer)
    button = ButtonPtt(
        _recording_handlers(events),
        should_record_short_press=lambda: True,
    )

    button.handle_press()
    button.handle_release()

    assert events == ["press"]
    assert button.state == PttState.IDLE
    FakeTimer.timers[-1].fire()

    assert events == ["press", "release"]
    assert button.state == PttState.BUSY


def test_recorded_short_press_double_click_switches_before_auth_release(monkeypatch):
    """本人確認用の短押し中でも2回押しなら録音を破棄してスロット切替する。"""
    events = []
    times = iter([1.00, 1.10, 1.30, 1.40])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    FakeTimer.timers = []
    monkeypatch.setattr("argos.hardware.button.Timer", FakeTimer)
    button = ButtonPtt(
        _recording_handlers(events),
        should_record_short_press=lambda: True,
    )

    button.handle_press()
    button.handle_release()
    button.handle_press()
    button.handle_release()

    assert FakeTimer.timers[-1].cancelled is True
    assert events == ["press", "cancel", "double"]
    assert button.state == PttState.IDLE


def test_busy_press_starts_listening():
    events = []
    button = ButtonPtt(_recording_handlers(events))

    button.mark_busy()
    button.handle_press()

    assert events == ["press"]
    assert button.state == PttState.LISTENING


def test_busy_press_can_continue_to_recording_release(monkeypatch):
    events = []
    times = iter([20.0, 21.0])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.mark_busy()
    button.handle_press()
    button.handle_release()

    assert events == ["press", "release"]
    assert button.state == PttState.BUSY


def test_previous_processing_finish_does_not_clear_new_recording(monkeypatch):
    events = []
    times = iter([40.0, 42.0])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.mark_busy()
    button.handle_press()
    button.mark_idle()
    button.handle_release()

    assert events == ["press", "release"]
    assert button.state == PttState.BUSY


def test_busy_short_press_cancels_recording(monkeypatch):
    events = []
    times = iter([30.0, 30.1])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    button = ButtonPtt(_recording_handlers(events))

    button.mark_busy()
    button.handle_press()
    button.handle_release()

    assert events == ["press", "cancel"]
    assert button.state == PttState.IDLE


def _press_twice(button):
    """2回押して離す。"""
    button.handle_press()
    button.handle_release()
    button.handle_press()
    button.handle_release()


def test_slow_double_click_is_missed_with_default_timing(monkeypatch):
    """既定の判定時間では、0.5秒押す2回押しはダブルクリックにならない。"""
    events = []
    times = iter([1.00, 1.50, 1.80, 2.20])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))

    _press_twice(_record_events(events))

    assert "double" not in events


def test_configured_timing_accepts_slow_double_click(monkeypatch):
    """判定時間を延ばすと、押下0.5秒・離してから次に離すまで0.7秒の2回押しでもダブルクリックになる。"""
    events = []
    times = iter([1.00, 1.50, 1.80, 2.20])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))

    _press_twice(_record_events(events, DoubleClickTiming(max_press_seconds=0.6, max_gap_seconds=0.8)))

    assert events == ["press", "cancel", "press", "cancel", "double"]


def test_configured_gap_is_used_for_deferred_short_release(monkeypatch):
    """ロック中の短押しは、設定した間隔だけ待ってから本人確認へ渡す。"""
    intervals = []

    class RecordingTimer(FakeTimer):
        """待ち時間を記録するタイマー。"""

        def __init__(self, interval, callback):
            """待ち時間を記録してから通常どおり保存する。"""
            intervals.append(interval)
            super().__init__(interval, callback)

    times = iter([1.00, 1.10])
    monkeypatch.setattr("argos.hardware.button.time.monotonic", lambda: next(times))
    monkeypatch.setattr("argos.hardware.button.Timer", RecordingTimer)
    button = ButtonPtt(
        PttHandlers(
            on_press=lambda: None,
            on_release=lambda: None,
            on_double_click=lambda: None,
            on_cancel=lambda: None,
        ),
        should_record_short_press=lambda: True,
        timing=DoubleClickTiming(max_gap_seconds=0.9),
    )

    button.handle_press()
    button.handle_release()

    assert intervals == [0.9]


@pytest.mark.parametrize("field", ["max_press_seconds", "max_gap_seconds"])
def test_timing_rejects_non_positive_seconds(field):
    """0以下の判定時間は、項目名を添えて設定の誤りにする。"""
    with pytest.raises(ValueError, match=field):
        DoubleClickTiming(**{field: 0})
