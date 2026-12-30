"""ARGOSから鳴らす音の出力先（SpeechRoute）と、端末への配布（TerminalNoticeHub）のテスト。"""

import queue

from argos.core.speech_route import (
    NOTICE_RETENTION_SECONDS,
    RESEND_WINDOW_SECONDS,
    SpeechRoute,
    TerminalNoticeHub,
)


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


def _texts(listener):
    """受け口に入っている知らせの本文を、届いた順に取り出す。"""
    return [listener.get_nowait()["text"] for _ in range(listener.qsize())]


def test_notice_hub_resends_recent_notices_to_reconnected_terminal():
    """どこまで受け取ったか分からない端末には、直前の知らせだけを送り直す。"""
    now_seconds = [1000.0]
    hub = TerminalNoticeHub(clock=lambda: now_seconds[0])
    assert hub.publish({"text": "古い"}) == 0
    now_seconds[0] += RESEND_WINDOW_SECONDS + 1
    dead_listener = hub.subscribe()
    assert hub.publish({"text": "切れた接続へ送った"}) == 1
    hub.unsubscribe(dead_listener)
    assert hub.publish({"text": "切れている間"}) == 0

    listener = hub.subscribe()
    hub.publish({"text": "つないだあと"})

    assert _texts(listener) == ["切れた接続へ送った", "切れている間", "つないだあと"]


def test_notice_hub_resends_only_after_last_received_notice():
    """最後に受け取った番号を伝えた端末には、その続きだけを、とっておく時間の範囲で送り直す。"""
    now_seconds = [1000.0]
    hub = TerminalNoticeHub(clock=lambda: now_seconds[0])
    listener = hub.subscribe()
    hub.publish({"text": "受け取った"})
    hub.publish({"text": "届かなかった"})
    received_id = listener.get_nowait()["id"]
    now_seconds[0] += RESEND_WINDOW_SECONDS + 1

    assert _texts(hub.subscribe(received_id)) == ["届かなかった"]
    assert _texts(hub.subscribe(received_id + 1)) == []
    now_seconds[0] += NOTICE_RETENTION_SECONDS
    assert _texts(hub.subscribe(received_id)) == []
