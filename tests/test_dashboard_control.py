"""ダッシュボードからの操作・外部通知の知らせ方・会話の引き継ぎのテスト。"""

import base64
import threading
import time
from dataclasses import replace

import pytest
from test_app import _patch_app, _settings

from argos.core.app import ArgosApp
from argos.core.dashboard_control import volume_from
from argos.core.session_compaction import compaction_prompt


def _app(monkeypatch, **overrides):
    """設定を上書きした ARGOS を作る。"""
    _patch_app(monkeypatch)
    return ArgosApp(replace(_settings(), **overrides))


def _wait_until(predicate, timeout_seconds=2.0):
    """条件が成り立つまで待つ。"""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_volume_from_rejects_non_number():
    """音量が数として読めなければ ValueError にする。"""
    assert volume_from({}, 40) == 40
    assert volume_from({"volume": "55"}, 40) == 55
    with pytest.raises(ValueError, match="音量は数値で指定してください"):
        volume_from({"volume": True}, 40)
    with pytest.raises(ValueError, match="音量は数値で指定してください"):
        volume_from({"volume": [1]}, 40)


def test_unknown_action_is_rejected(monkeypatch):
    """知らない操作は ValueError にする。"""
    app = _app(monkeypatch)

    with pytest.raises(ValueError, match="未対応の操作です: 不明"):
        app._dashboard_control.handle({"action": "不明"})


def test_mute_while_speaking_returns_to_ready(monkeypatch):
    """読み上げ中にミュートしたら、状態を待機へ戻す。"""
    app = _app(monkeypatch)
    app._dashboard_state.set_status("speaking", "読み上げ中")

    app._dashboard_control.set_muted(True)

    assert app._dashboard_state.status_code() == "ready"


def test_audio_state_save_failure_is_reported(monkeypatch):
    """音量の保存に失敗したら、エラーとして知らせる。"""
    app = _app(monkeypatch)

    def failing_save(_volume, _muted):
        """保存の失敗を起こす。"""
        raise OSError("書けない")

    monkeypatch.setattr(app._audio_state, "save", failing_save)

    app._dashboard_control.save_audio_state()

    notifications = app._dashboard_state.snapshot()["notifications"]
    assert any("書けない" in item["text"] for item in notifications)


def test_compaction_requires_memory_enabled(monkeypatch):
    """会話履歴の引き継ぎが無効なら、引き継ぎを始めない。"""
    app = _app(monkeypatch)

    with pytest.raises(ValueError, match="会話履歴の引き継ぎが無効です"):
        app._dashboard_control.handle({"action": "compact_agent_session"})


def test_compaction_without_history_is_rejected(monkeypatch):
    """引き継ぐ会話がなければ、引き継ぎを始めない。"""
    app = _app(monkeypatch, conversation_memory_enabled=True)

    with pytest.raises(ValueError, match="引き継ぐ会話履歴がありません"):
        app._dashboard_control.handle({"action": "compact_agent_session"})


def test_compaction_saves_summary_and_resets_session(monkeypatch):
    """会話履歴を要約して保存し、新しいセッションを準備する。"""
    app = _app(monkeypatch, conversation_memory_enabled=True)
    app._dashboard_state.add_message_to_slot("作業", "codex", "user", "地図を出して")
    app._dashboard_state.add_message_to_slot("作業", "codex", "assistant", "出したよ")
    saved = []
    app._agent.save_resume_memory = saved.append

    result = app._dashboard_control.handle({"action": "compact_agent_session"})

    assert result["session_compaction_started"] is True
    assert _wait_until(lambda: getattr(app._agent, "reset", False))
    assert saved == ["応答"]
    assert app._agent.asked[0].endswith("ユーザー: 地図を出して\nアシスタント: 出したよ")
    titles = [item["title"] for item in app._dashboard_state.snapshot()["notifications"]]
    assert "会話を引き継ぎ" in titles


def test_compaction_reports_agent_without_memory(monkeypatch):
    """要約を保存できないエージェントなら、エラーとして知らせ、処理中の印を外す。"""
    app = _app(monkeypatch, conversation_memory_enabled=True)
    app._dashboard_state.add_message_to_slot("作業", "codex", "user", "こんにちは")

    app._dashboard_control.handle({"action": "compact_agent_session"})

    assert _wait_until(
        lambda: any("引き継ぎ要約を保存できませんでした" in item["text"] for item in app._dashboard_state.snapshot()["notifications"])
    )
    assert _wait_until(lambda: not app._dashboard_state.snapshot()["slots"][0].get("busy"))


def test_compaction_prompt_labels_roles():
    """要約の依頼は、話した人を付けた会話の行で作る。"""
    messages = [
        {"id": "1", "role": "user", "text": "質問", "streaming": False, "created_at": ""},
        {"id": "2", "role": "assistant", "text": "回答", "streaming": False, "created_at": ""},
    ]

    assert compaction_prompt(messages).endswith("ユーザー: 質問\nアシスタント: 回答")


def test_notification_event_starts_only_for_sound_or_speech(monkeypatch):
    """音か読み上げを求める通知だけを、別スレッドで知らせる。"""
    app = _app(monkeypatch)
    announced = []
    monkeypatch.setattr(app._notification_announcer, "announce", announced.append)

    app._notification_announcer.on_event({"type": "overlay", "speak": True})
    app._notification_announcer.on_event({"type": "notification", "title": "静か"})
    app._notification_announcer.on_event({"type": "notification", "title": "鳴らす", "sound": True})

    assert _wait_until(lambda: len(announced) == 1)
    assert announced[0]["title"] == "鳴らす"


def test_notification_sound_failure_is_reported(monkeypatch):
    """通知音を鳴らせなければ、エラーとして知らせる。"""
    app = _app(monkeypatch, dry_run=False)

    def failing_play(_wav):
        """再生の失敗を起こす。"""
        raise RuntimeError("鳴らない")

    monkeypatch.setattr(app._audio, "play_wav", failing_play)

    app._notification_announcer.announce({"type": "notification", "title": "x", "sound": True})

    assert any("鳴らない" in item["text"] for item in app._dashboard_state.snapshot()["notifications"])


def _announce_alarm(monkeypatch, *, uses_terminal, is_connected, is_muted=False):
    """音と読み上げを求める通知を1件知らせ、母艦で鳴らした音と、端末へ送った知らせを返す。"""
    app = _app(monkeypatch, dry_run=False)
    monkeypatch.setattr("argos.core.notification_announcer.build_alarm_sound", lambda _rate: b"ALARM")
    monkeypatch.setattr(app._speech, "_status_audio", lambda _text: b"VOICE")
    monkeypatch.setattr(app._speech, "is_muted", lambda: is_muted)
    played = []
    monkeypatch.setattr(app._audio, "play_wav", lambda wav: played.append(wav) or True)
    if uses_terminal:
        app._terminal_gateway.use_terminal_speech()
    listener = app._terminal_gateway.subscribe_notices() if is_connected else None

    app._notification_announcer.announce({"type": "notification", "title": "到着", "text": "電話する", "sound": "alarm", "speak": True})

    sent = []
    while listener is not None and not listener.empty():
        notice = listener.get_nowait()
        sent.append((base64.b64decode(notice["data"]), notice["text"]))
    return played, sent


def test_notification_sounds_on_the_terminal_used_last(monkeypatch):
    """最後に端末で話していたら、通知音と読み上げを端末へ送り、母艦では鳴らさない。"""
    played, sent = _announce_alarm(monkeypatch, uses_terminal=True, is_connected=True)
    assert played == [] and sent == [(b"ALARM", ""), (b"VOICE", "到着。電話する")]


@pytest.mark.parametrize(("uses_terminal", "is_connected"), [(False, True), (True, False)])
def test_notification_sounds_on_the_mothership_otherwise(monkeypatch, uses_terminal, is_connected):
    """最後に母艦で話していたとき、または端末がつながっていないときは、母艦で鳴らす。"""
    played, sent = _announce_alarm(monkeypatch, uses_terminal=uses_terminal, is_connected=is_connected)
    assert played == [b"ALARM", b"VOICE"] and sent == []


def test_muted_notification_is_not_sent_to_the_terminal(monkeypatch):
    """ミュート中は端末へ送らず、母艦の扱い（通知音だけ）のままにする。"""
    played, sent = _announce_alarm(monkeypatch, uses_terminal=True, is_connected=True, is_muted=True)
    assert played == [b"ALARM"] and sent == []


def test_notification_waits_for_playing_audio(monkeypatch, capsys):
    """ほかの音が鳴っている間は、鳴り終わるまで読み上げを待つ。"""
    app = _app(monkeypatch)
    monkeypatch.setattr("argos.core.notification_announcer.AUDIO_WAIT_POLL_SECONDS", 0.01)
    app._audio.playing = True
    threading.Timer(0.05, lambda: setattr(app._audio, "playing", False)).start()

    app._notification_announcer.announce({"type": "notification", "title": "予定", "speak": True})

    assert "予定" in capsys.readouterr().out


def test_ptt_release_is_ignored_while_microphone_is_off(monkeypatch):
    """マイクを止めている間は、PTT を離しても処理を始めない。"""
    app = _app(monkeypatch)
    app._dashboard_control.set_microphone_enabled(False)
    started = []
    monkeypatch.setattr(app, "_start_worker", started.append)

    app._ptt.release()

    assert started == []
    assert app._dashboard_state.status_code() == "ready"
