"""連打・合成中キャンセル・例外後の最新案内を検証する。"""

import threading

from argos.core.slot_announcer import SlotAnnouncer


def test_burst_only_announces_latest():
    """連打中は途中の案内を読み上げず、最後だけを処理する。"""
    seen = []
    done = threading.Event()
    def announce(name, cancelled):
        """処理されたスロットを記録する。"""
        seen.append(name)
        done.set()
    announcer = SlotAnnouncer(announce, delay=0.02)
    for name in ("A", "B", "C"):
        announcer.request(name)
    assert done.wait(1)
    assert seen == ["C"]


def test_new_request_cancels_inflight_without_blocking():
    """合成が止まっていても入力は戻り、途中の予約を捨てて最新へ進む。"""
    started, release, done = (threading.Event() for _ in range(3))
    seen = []
    predicates = []
    def announce(name, cancelled):
        """最初の合成だけ止めて、キャンセル後は再生しない。"""
        if name == "A":
            predicates.append(cancelled)
            started.set()
            assert release.wait(1)
        if not cancelled():
            seen.append(name)
        if name == "C":
            done.set()
    announcer = SlotAnnouncer(announce, delay=0)
    announcer.request("A")
    assert started.wait(1)
    announcer.request("B")
    announcer.request("C")
    assert predicates[0]()
    release.set()
    assert done.wait(1)
    assert seen == ["C"]


def test_cancel_pending_and_recover_from_exception():
    """PTT相当のキャンセルで予約を消し、例外後も新しい案内を実行できる。"""
    entered, release, done = (threading.Event() for _ in range(3))
    seen = []
    def announce(name, cancelled):
        """最初の案内で例外を起こす。"""
        if name == "A":
            entered.set()
            assert release.wait(1)
            raise RuntimeError("テスト用")
        seen.append(name)
        done.set()
    announcer = SlotAnnouncer(announce, delay=0)
    announcer.request("A")
    assert entered.wait(1)
    announcer.request("B")
    announcer.cancel()
    assert announcer._pending is None
    announcer.request("C")
    release.set()
    assert done.wait(1)
    assert seen == ["C"]
