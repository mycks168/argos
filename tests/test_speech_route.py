"""ARGOSから鳴らす音の出力先（SpeechRoute）と、端末への配布（TerminalNoticeHub）のテスト。"""

import queue

from argos.core.speech_route import SpeechRoute, TerminalNoticeHub


def test_speech_route_starts_at_mothership_and_follows_last_use():
    """起動時は母艦で、最後に音声で操作された側へ切り替わる。"""
    route = SpeechRoute()
    assert route.is_terminal() is False
    route.use_terminal()
    route.use_terminal()
    assert route.is_terminal() is True
    route.use_mothership()
    assert route.is_terminal() is False


def test_notice_hub_delivers_to_every_listener_and_drops_overflow():
    """つながっている通知ストリームすべてへ配り、あふれた分は捨てる。"""
    hub = TerminalNoticeHub(max_pending=1)
    assert hub.has_listeners() is False
    assert hub.publish({"event": "notice"}) == 0
    first = hub.subscribe()
    second = hub.subscribe()
    assert hub.publish({"event": "notice", "text": "1"}) == 2
    assert first.get_nowait()["text"] == "1"
    assert hub.publish({"event": "notice", "text": "2"}) == 1
    assert second.get_nowait()["text"] == "1"
    hub.unsubscribe(second)
    hub.unsubscribe(second)
    hub.unsubscribe(first)
    assert hub.has_listeners() is False
    assert isinstance(first, queue.Queue)
