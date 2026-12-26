import json
import os
from http.client import HTTPConnection
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import yaml

from argos.services.dashboard import location as dashboard_location
from argos.services.dashboard import page_routes, settings_routes
from argos.services.dashboard.dashboard_models import (
    NotificationLook,
    NotificationSpeech,
    OverlayContent,
)
from argos.services.dashboard.event_payloads import apply_event
from argos.services.dashboard.location import (
    parse_gpsd_tpv,
    parse_nmea_location,
    parse_remote_location,
)
from argos.services.dashboard.server import DashboardServer
from argos.services.dashboard.server_config import (
    DashboardHandlers,
    DashboardServerConfig,
    DashboardView,
    LocationSource,
    UploadStore,
)
from argos.services.dashboard.state import DashboardState
from argos.services.dashboard.upload_routes import prune_uploads


def _read_json(url, method="GET", payload=None, token=""):
    """HTTP APIを呼び出してJSONレスポンスを返す。"""
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=body, headers=headers, method=method)
    with urlopen(request, timeout=2) as response:
        return response.status, json.loads(response.read())


def test_dashboard_state_keeps_messages_notifications_and_status():
    """画面へ表示する状態をまとめて保持できる。"""
    state = DashboardState()
    state.set_status("thinking", "考え中")
    state.set_agent("アンチグラビティ", "antigravity", "Gemini Test")
    state.set_audio_muted(True)
    state.set_audio_volume(64)
    state.set_microphone_enabled(False)
    state.set_wifi_status(
        {
            "connected": True,
            "interface": "wlan0",
            "ssid": "車内WiFi",
            "quality": 71,
            "level_dbm": -45,
        }
    )
    state.set_agent_usage(
        "antigravity",
        {
            "available": True,
            "label": "利用枠",
            "five_hour": {"label": "5時間", "remain_percentage": 95.0, "use_percentage": 5.0, "reset_at": "10:00"},
            "weekly": {"label": "週間", "remain_percentage": 34.0, "use_percentage": 66.0, "reset_at": "06/19 06:59"},
            "other_text": "878 credits",
            "error": "",
        },
    )
    message_id = state.add_message("assistant", "", streaming=True)
    state.append_message(message_id, "返答")
    state.finish_message(message_id)
    state.add_notification("メール", "新着があります", source="mail")

    snapshot = state.snapshot()

    assert snapshot["status"]["code"] == "thinking"
    assert snapshot["agent"]["name"] == "アンチグラビティ"
    assert snapshot["agent"]["provider"] == "antigravity"
    assert snapshot["agent"]["model"] == "Gemini Test"
    assert snapshot["slots"][0]["name"] == "アンチグラビティ"
    assert snapshot["slots"][0]["active"] is True
    assert snapshot["audio"]["muted"] is True
    assert snapshot["audio"]["volume"] == 64
    assert snapshot["microphone"]["enabled"] is False
    assert snapshot["network"]["wifi"]["connected"] is True
    assert snapshot["network"]["wifi"]["ssid"] == "車内WiFi"
    assert snapshot["network"]["wifi"]["quality"] == 71
    assert snapshot["agent_usage"]["current"]["weekly"]["remain_percentage"] == 34.0
    assert snapshot["display_activity"]["sequence"] == 0
    assert snapshot["messages"][0]["text"] == "返答"
    assert snapshot["messages"][0]["streaming"] is False
    assert snapshot["notifications"][0]["title"] == "メール"


def test_dashboard_state_uses_remote_slot_usage_provider():
    """リモートスロットでも接続先プロバイダの利用枠を現在値として返す。"""
    state = DashboardState()
    state.set_agent_usage("codex", {"available": True, "label": "Codex"})

    state.set_agent("mint-codex", "remote", usage_provider="codex")

    snapshot = state.snapshot()
    assert snapshot["agent"]["provider"] == "remote"
    assert snapshot["agent"]["usage_provider"] == "codex"
    assert snapshot["agent_usage"]["current"]["provider"] == "codex"


def test_dashboard_state_wake_display_updates_activity():
    """音声再生などで画面を起こすためのアクティビティを更新できる。"""
    state = DashboardState()

    state.wake_display()
    snapshot = state.snapshot()

    assert snapshot["display_activity"]["sequence"] == 1
    assert snapshot["display_activity"]["updated_at"]


def test_dashboard_state_notifies_subscribers():
    """状態更新をSSE用キューへ通知する。"""
    state = DashboardState()
    subscriber = state.subscribe()

    state.add_message("user", "こんにちは")

    assert subscriber.get(timeout=1) > 0
    state.unsubscribe(subscriber)


def test_dashboard_state_keeps_messages_per_agent_slot():
    """会話履歴は現在スロットごとに分けて表示する。"""
    state = DashboardState()
    state.set_agent("作業", "codex")
    first_id = state.add_message("assistant", "作業スロット")

    state.set_agent("調査", "antigravity")
    assert state.snapshot()["messages"] == []
    second_id = state.add_message("assistant", "調査スロット", streaming=True)

    state.set_agent("作業", "codex")
    snapshot = state.snapshot()
    assert [message["text"] for message in snapshot["messages"]] == ["作業スロット"]

    state.append_message(second_id, " 続き")
    state.finish_message(second_id)
    state.set_agent("調査", "antigravity")
    snapshot = state.snapshot()
    assert [message["text"] for message in snapshot["messages"]] == ["調査スロット 続き"]
    assert snapshot["messages"][0]["streaming"] is False
    assert first_id != second_id


def test_dashboard_state_streams_message_to_inactive_slot():
    """選択状態を変えず指定スロットの応答を逐次更新できる。"""
    state = DashboardState()
    state.set_agent("作業", "codex")
    message_id = state.add_message_to_slot(
        "調査",
        "claude",
        "assistant",
        "",
        streaming=True,
    )

    state.append_message(message_id, "回答")
    assert state.slot_messages("調査", "claude")[0]["text"] == "回答"
    assert state.slot_messages("調査", "claude")[0]["streaming"] is True


def test_dashboard_state_reconciles_partial_runner_result() -> None:
    """切断前の部分回答はRunnerの完成結果で置き換え、重複を作らない。"""
    state = DashboardState()
    state.add_message_to_slot("クロード", "claude", "assistant", "回答の途中")

    assert state.reconcile_runner_result("クロード", "claude", "回答の途中から最後まで") is True
    messages = state.slot_messages("クロード", "claude")
    assert [message["text"] for message in messages] == ["回答の途中から最後まで"]


def test_dashboard_state_does_not_reconcile_unrelated_runner_result() -> None:
    """別ターンと思われる最新回答は上書きしない。"""
    state = DashboardState()
    state.add_message_to_slot("クロード", "claude", "assistant", "新しい回答")

    assert state.reconcile_runner_result("クロード", "claude", "古い完成回答") is False
    assert state.slot_messages("クロード", "claude")[0]["text"] == "新しい回答"


def test_dashboard_state_tracks_slot_unread_and_busy():
    """スロットごとの未読と処理中状態を保持する。"""
    state = DashboardState()
    state.set_slots([("作業", "codex", "gpt-test"), ("調査", "antigravity", "Gemini Test")])
    state.set_agent("作業", "codex")
    state.set_slot_busy("調査", "antigravity", True)
    state.set_slot_unread("調査", "antigravity", True)

    snapshot = state.snapshot()
    slots = {slot["name"]: slot for slot in snapshot["slots"]}

    assert slots["作業"]["active"] is True
    assert slots["調査"]["busy"] is True
    assert slots["調査"]["unread"] is True
    assert slots["作業"]["model"] == "gpt-test"

    state.set_agent("調査", "antigravity")
    slots = {slot["name"]: slot for slot in state.snapshot()["slots"]}
    assert slots["調査"]["active"] is True
    assert slots["調査"]["unread"] is False


def test_dashboard_state_deduplicates_consecutive_internal_errors():
    """同一の内部エラーが連続しても通知を増やさない。"""
    state = DashboardState()

    first_id = state.add_error_notification("VOICEVOX", "接続できません")
    second_id = state.add_error_notification("VOICEVOX", "接続できません")

    snapshot = state.snapshot()
    assert first_id == second_id
    assert len(snapshot["notifications"]) == 1
    assert snapshot["notifications"][0]["priority"] == "high"


def test_apply_event_supports_messages_status_and_clear():
    """外部APIから会話、状態、通知削除を更新できる。"""
    state = DashboardState()

    apply_event(state, {"type": "user_message", "text": "ユーザー発話"})
    apply_event(state, {"type": "agent_message", "text": "ARGOS返答"})
    apply_event(state, {"type": "status", "code": "thinking", "label": "考え中"})
    state.add_notification("通知", "本文")
    apply_event(state, {"type": "clear_notifications"})

    snapshot = state.snapshot()
    assert [message["role"] for message in snapshot["messages"]] == ["user", "assistant"]
    assert snapshot["status"]["code"] == "thinking"
    assert snapshot["notifications"] == []


def test_apply_event_rejects_unknown_type():
    """未対応イベントはエラーにする。"""
    with pytest.raises(ValueError, match="未対応"):
        apply_event(DashboardState(), {"type": "unknown"})


def test_dashboard_server_serves_html_snapshot_and_authenticated_events(tmp_path):
    """画面配信とBearer認証付きイベントAPIを利用できる。"""
    state = DashboardState()
    snapshot_path = tmp_path / "camera-latest.jpg"
    snapshot_path.write_bytes(b"jpeg-data")
    server = DashboardServer(state, DashboardServerConfig("127.0.0.1", 0, "secret", camera_snapshot_path=snapshot_path, view=DashboardView(screensaver_seconds=12.5, default_font_size="small")))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        with urlopen(base_url + "/", timeout=2) as response:
            html = response.read().decode("utf-8")
        assert "ARGOS Dashboard" in html
        assert "cursor: none" in html
        assert "cursor: none !important" in html
        assert "nextNotifications !== previousNotifications" in html
        assert "previousMessages = \"\";" in html
        assert "previousNotifications = \"\";" in html
        assert "renderSlots(state);" in html
        # オーバーレイ表示中も、各スロットに置かれている標準ビューだけを隠す（入れ替え後の反対側を隠さない）。
        assert "viewIn(slotContainerCenter)" in html and "viewIn(slotContainerRight)" in html
        assert "touch-action: pan-y" in html
        assert "followLatestMessage" in html
        assert "const visibleMessages = withTimeLabels(state.messages);" in html
        assert "state.notifications.slice().reverse()" in html
        assert "state.notifications.slice(-4)" not in html
        assert ".notifications::-webkit-scrollbar" in html
        assert "id=\"splash\"" in html
        assert "showSplash()" in html
        assert 'pageQuery.get("from")' in html
        assert 'window.history.replaceState({}, "", window.location.pathname)' in html
        assert "if (skipInitialSplash)" in html
        assert 'data-code="booting"' in html
        assert 'stream.addEventListener("open", refresh)' in html
        assert 'data-code="locked"' in html
        assert 'data-code="alert"' in html
        assert 'body[data-status-code="listening"]::before' in html
        assert 'body[data-status-code="transcribing"]::before' in html
        assert 'body[data-status-code="transcribing"]::after' in html
        assert 'body[data-status-code="thinking"]::after' in html
        assert ".status[data-code=\"transcribing\"] .status-dot" in html
        assert "status-frame-flow" in html
        assert 'document.body.dataset.statusCode = displayStatus.code || "ready";' in html
        assert "CURRENT SLOT" in html
        assert 'id="agent-name"' in html
        assert 'id="agent-usage"' in html
        assert "renderAgentUsage(state.agent_usage?.current)" in html
        assert "formatUsageBucket(bucket)" in html
        assert 'id="agent-selector"' in html
        assert 'id="slot-menu"' in html
        assert 'agentSelector.addEventListener("click"' in html
        assert 'slotMenu.addEventListener("click"' in html
        assert 'id="session-compact-button"' in html
        assert "state.capabilities?.conversation_memory" in html
        assert "availableSlots = state.slots || []" in html
        assert "state.agent?.provider" in html
        assert "state.agent?.model" in html
        assert 'class="brand-row"' in html
        assert 'id="bluetooth-devices"' in html
        assert 'id="sp-bluetooth-devices"' in html
        assert "renderBluetoothDevices(state.bluetooth_devices)" in html
        assert 'class="brand-controls"' in html
        assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in html
        assert "@media (min-width: 761px) and (max-width: 900px)" in html
        assert ".notifications-panel { grid-column: auto; min-height: 0; }" in html
        assert '.network-status[data-connected="false"]' in html
        assert "display: none;" in html
        assert 'id="mute-button"' in html
        assert 'id="microphone-button"' in html
        assert 'id="volume-slider"' in html
        assert 'aria-label="読み上げ音量"' in html
        assert 'sendControl("set_volume", {volume})' in html
        assert 'id="session-reset-button"' in html
        assert "セッションリセット" in html
        assert "もう一度で実行" in html
        assert 'sendControl("reset_agent_session")' in html
        assert 'aria-label="フォントサイズ"' in html
        assert 'data-font-size-option="small"' in html
        assert 'data-font-size-option="medium"' in html
        assert 'data-font-size-option="large"' in html
        assert 'data-font-size-option="xlarge"' in html
        assert 'const fontSizeStorageKey = "argos-dashboard-font-size";' in html
        assert "const defaultFontSize = \"small\";" in html
        assert "applyFontSize(localStorage.getItem(fontSizeStorageKey) || defaultFontSize)" in html
        assert '--message-font-size: 14px;' in html
        assert '--notice-title-font-size: 13px;' in html
        assert 'body[data-font-size="large"]' in html
        assert ">ミュート</button>" in html
        assert ">マイクOFF</button>" in html
        assert 'sendControl(microphoneEnabled ? "disable_microphone" : "enable_microphone")' in html
        assert "applyControlResult(await response.json())" in html
        assert 'muted ? "ミュート中" : "ミュート"' in html
        assert "border-radius: 8px" in html
        assert "opacity: 0.72" in html
        assert "const dashboardToken = \"secret\";" in html
        assert "const screensaverTimeoutMs = Math.max(0, Number(12.5) * 1000);" in html
        assert 'id="screensaver"' in html
        assert "resetScreensaver()" in html
        assert "idleScreen.update({...state, status: displayStatus})" in html
        assert '/static/idle_screen.js' in html
        assert '/static/idle_screen.css' in html
        assert '"pointermove"' not in html
        assert 'data-code="muted"' in html
        assert 'id="slot-center"' in html
        assert 'id="slot-right"' in html
        assert 'id="iframe-center"' in html
        assert 'id="iframe-right"' in html
        assert 'id="swap-button"' in html
        assert 'sendEvent("clear_overlay", { target_slot: slot })' in html
        assert 'fetch("/api/terminal/slots/select"' in html
        assert 'selectAgentSlot(selected.name || "", selected.provider || "")' in html
        assert 'id="text-composer"' in html
        assert 'id="text-input"' in html
        assert '"Content-Type": "text/plain; charset=utf-8"' in html
        assert '"Accept": "text/event-stream"' in html
        assert 'fetch("/api/terminal/turn"' in html
        assert 'id="voice-input-button"' in html
        assert '"audio/mp4;codecs=mp4a.40.2"' in html
        assert "navigator.mediaDevices.getUserMedia" in html
        assert '\"Accept\": \"text/event-stream, audio/wav\"' in html
        assert "consumeVoiceTurnEvents(response.body, playbackGeneration, slotKey)" in html
        assert "const inFlightTextSlots = new Map();" in html
        assert "isSlotTurnInFlight(currentAgentSlotKey)" in html
        assert "textInput.disabled = false;" in html
        # 送信が母艦へ届かなかったときに理由を画面へ出す（端末のエラー表示に合わせる）。
        assert 'id="text-composer-error"' in html
        assert "setTextComposerError(describeTurnSendError(error));" in html
        assert '"母艦に繋がらないみたい"' in html
        assert "await describeTurnResponseError(response)" in html
        assert "let pttActiveKey = null;" in html
        assert 'const isPttKey = event.code === "Space"' in html
        assert 'setVoiceState("recording");' in html
        assert 'voiceState === "recording"' in html
        assert 'statusLabel.textContent = statusLabels.listening;' in html
        assert 'if (!currentAgentSlotKey) return;' in html
        assert 'voiceState !== "recording" && currentAgentSlotKey' in html
        assert 'async function startVoiceRecording(isPushToTalk = false)' in html
        assert 'async function stopVoiceRecording(isPushToTalk = false)' in html
        assert 'let pttReleasePending = false;' in html
        assert 'sendControl("cancel_audio")' in html
        assert "new ArgosBrowserAudio.AudioPlayer" in html
        assert "slotAudio.cancel()" in html
        assert "slotAudio.enqueue(slotKey, {data:base64Data}, playbackGeneration)" in html
        assert "await voicePlaybackChain" not in html
        assert 'const browserStatusCode = {recording: "listening", processing: "thinking", playing: "speaking"}[voiceState]' in html
        assert "__ARGOS_STATUS_LABELS__" not in html
        assert '"thinking": "\\u8003\\u3048\\u4e2d"' in html
        assert '<script src="/static/browser_audio.js"></script>' in html
        assert 'data-layout="standard"' in html

        with urlopen(base_url + "/sp", timeout=2) as response:
            assert response.headers["Cache-Control"] == "no-store"
            sp_html = response.read().decode("utf-8")
        assert 'data-layout="sp"' in sp_html
        assert 'id="sp-status-button"' in sp_html
        assert 'body[data-layout="sp"].sp-left-pinned' in sp_html
        assert 'window.visualViewport?.addEventListener("resize", updateSpViewport)' in sp_html
        assert 'body[data-layout="sp"] .dashboard' in sp_html
        assert 'const spNotificationSeenAtStorageKey = "argos-sp-notification-seen-at";' in sp_html
        assert "if (rightOpen) markSpNotificationsSeen();" in sp_html
        assert "latestNotifications.filter" in sp_html
        assert 'id="layout-switch-grid"' in html
        assert 'data-default-layout-option="grid"' in html

        with urlopen(base_url + "/grid", timeout=2) as response:
            assert response.headers["Cache-Control"] == "no-store"
            grid_html = response.read().decode("utf-8")
        assert "ARGOS スロット一覧" in grid_html
        assert "/api/terminal/turn?${query}" in grid_html
        assert 'Accept: "text/event-stream, audio/wav"' in grid_html
        assert '(slot.type || "local") === "local"' in grid_html
        assert 'const dashboardToken = "secret";' in grid_html
        assert "height: 100dvh" in grid_html
        assert "grid-template-rows: auto minmax(0, 1fr)" in grid_html
        assert "grid-auto-rows: minmax(360px, 1fr)" in grid_html
        assert ".messages { min-height: 0; overflow: auto; padding: 6px 8px; }" in grid_html
        assert ".message { width: fit-content; max-width: 92%; margin: 3px 0; padding: 4px 8px;" in grid_html
        assert 'text: String(message.text ?? "").trim()' in grid_html
        assert '<div class="msg-body">${bodyHtml}</div></div>`' in grid_html
        assert '#69b7e4' in grid_html
        assert '#f4d35e0d' in grid_html
        assert 'background: #070b0f' in grid_html
        assert '"#00b140"' in grid_html
        assert '"#ff4d4d"' in grid_html
        assert 'tile.dataset.attention = "true"' in grid_html
        assert 'tile.querySelector(".tile-status").textContent = "回答完了"' in grid_html
        assert 'tile.querySelector(".tile-status").textContent = "実行中"' in grid_html
        assert 'state.status.code !== "ready"' in grid_html
        assert "consumeTurnEvents(response, key, playbackGeneration)" in grid_html
        assert "if (result.done && pending.trim()) processBlock(pending);" in grid_html
        assert "const processBlock = block =>" in grid_html
        assert "tile.tabIndex = 0" in grid_html
        assert 'tile.setAttribute("role", "group")' in grid_html
        assert 'tile.focus({preventScroll: true})' in grid_html
        assert 'class="maximize"' in grid_html
        assert 'title="最大化">⛶</button>' in grid_html
        assert 'class="tile-actions"' in grid_html
        assert 'id="usage-button"' in grid_html
        assert 'id="settings-button"' in grid_html
        assert 'href="/?from=grid&amp;open=settings">⚙️ 設定</a>' in grid_html
        assert "shouldOpenSettings" in html
        assert 'height: 36px' in grid_html
        assert 'id="usage-dialog"' in grid_html
        assert 'latestState?.agent_usage?.providers' in grid_html
        assert 'class="usage-progress-bar"' in grid_html
        assert 'usageBucketMarkup("5時間"' in grid_html
        assert 'usageBucketMarkup("週間"' in grid_html
        assert 'messages.scrollTop = messages.scrollHeight' in grid_html
        assert 'requestAnimationFrame(scrollToLatest)' in grid_html
        assert 'window.setTimeout(scrollToLatest, 100)' in grid_html
        assert 'grid.scrollTop = gridScroll.top' in grid_html
        assert 'event.type === "dblclick"' not in grid_html
        assert 'tile.addEventListener("dblclick"' in grid_html
        assert 'classList.toggle("is-maximized")' in grid_html
        assert 'event.key !== "Escape"' in grid_html
        assert 'id="mute-button"' in grid_html
        assert 'event.code === "Space"' in grid_html
        assert 'const status = slotElements.get(key)?.querySelector(".tile-status");' in grid_html
        assert 'if (status) status.textContent = statusLabels.listening;' in grid_html
        assert "__ARGOS_STATUS_LABELS__" not in grid_html
        assert 'if (isPushToTalk && pttReleasePending)' in grid_html
        assert '/^F(1[3-9]|2[0-4])$/' in grid_html
        assert "playPendingAudio(key)" in grid_html
        assert 'event.event === "audio" && event.data' in grid_html
        assert 'action: "cancel_audio"' in grid_html
        assert "function cancelGridAudio()" in grid_html
        assert "new ArgosBrowserAudio.AudioPlayer" in grid_html
        assert "slotAudio.enqueue(key, {data:base64Data}, playbackGeneration)" in grid_html
        assert '<script src="/static/browser_audio.js"></script>' in grid_html
        assert '<script src="/static/message_text.js"></script>' in grid_html
        assert 'recordingSlotKey === key && recorder?.state === "recording"' in grid_html
        assert '!element.classList.contains("voice")' in grid_html
        assert 'audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}' in grid_html

        with urlopen(base_url + "/static/browser_audio.js", timeout=2) as response:
            assert response.headers["Content-Type"] == "application/javascript; charset=utf-8"
            browser_audio = response.read().decode("utf-8")
        assert "class AudioPlayer" in browser_audio
        assert "function parsePcm16Wav" in browser_audio

        with urlopen(base_url + "/static/message_text.js", timeout=2) as response:
            assert response.headers["Content-Type"] == "application/javascript; charset=utf-8"
            message_text = response.read().decode("utf-8")
        assert "ArgosMessageText" in message_text

        # 会話本文のリッチ表示に使う部品（表示処理・見た目・同梱ライブラリ）も配信する。
        for static_path, content_type, marker in (
            ("/static/message_view.js", "application/javascript; charset=utf-8", "ArgosMessageView"),
            ("/static/message_view.css", "text/css; charset=utf-8", ".msg-lightbox"),
            ("/static/vendor/markdown-it.min.js", "application/javascript; charset=utf-8", "markdownit"),
            ("/static/vendor/mermaid.min.js", "application/javascript; charset=utf-8", "mermaid"),
        ):
            with urlopen(base_url + static_path, timeout=5) as response:
                assert response.headers["Content-Type"] == content_type
                assert marker in response.read().decode("utf-8")

        with urlopen(base_url + "/camera/latest.jpg", timeout=2) as response:
            assert response.headers["Content-Type"] == "image/jpeg"
            assert response.read() == b"jpeg-data"

        status, body = _read_json(base_url + "/api/events", "POST", {"type": "notification", "title": "テスト"}, "secret")
        assert status == 201
        assert body["id"]

        status, body = _read_json(base_url + "/api/state")
        assert status == 200
        assert body["notifications"][0]["title"] == "テスト"
    finally:
        server.stop()


def test_dashboard_control_api_calls_handler():
    """ダッシュボード操作APIはBearer認証後にハンドラーを呼ぶ。"""
    calls = []

    def handle_control(payload):
        calls.append(payload)
        return {"muted": payload["action"] == "mute", "volume": payload.get("volume", 90)}

    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"), DashboardHandlers(control=handle_control))
    server.start()
    url = f"http://{server.address[0]}:{server.address[1]}/api/control"
    try:
        status, body = _read_json(url, "POST", {"action": "mute", "volume": 55}, "secret")
    finally:
        server.stop()

    assert status == 200
    assert body == {"muted": True, "volume": 55}
    assert calls == [{"action": "mute", "volume": 55}]


def test_dashboard_settings_page_and_authenticated_config_api(tmp_path, monkeypatch):
    """設定画面を配信し、認証付きAPIでYAMLを更新できる。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("audio:\n  output_volume: 70\n", encoding="utf-8")
    monkeypatch.setattr(
        settings_routes,
        "list_audio_devices",
        lambda: {"inputs": [{"value": "mic", "label": "USBマイク"}], "outputs": []},
    )
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", config_path=config_path))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        with urlopen(base_url + "/settings", timeout=2) as response:
            html = response.read().decode("utf-8")
        assert "ARGOS 設定" in html
        assert 'const dashboardToken = "secret";' in html
        assert "config.yamlの全項目" in html
        assert 'href="/?from=settings"' in html
        assert "設定名や説明を検索" in html
        assert "test-microphone" in html
        assert 'document.addEventListener("pointerdown"' in html
        assert 'target.closest("input, select, textarea, button, a, label, summary")' in html
        assert 'window.scrollBy({top: deltaY, left: 0, behavior: "auto"})' in html
        assert "body.drag-scrolling" in html
        assert "-webkit-user-select: none" in html
        assert "input, textarea { user-select: text" in html
        assert "startInertiaScroll(finished.velocity)" in html
        assert "requestAnimationFrame(step)" in html
        assert "Math.min(2.4, initialVelocity)" in html
        assert "stopInertiaScroll()" in html

        with pytest.raises(HTTPError) as error:
            _read_json(base_url + "/api/config")
        assert error.value.code == 401

        status, body = _read_json(base_url + "/api/config", token="secret")
        assert status == 200
        assert any(field["description"] for field in body["fields"])

        status, body = _read_json(base_url + "/api/config/audio-devices", token="secret")
        assert status == 200
        assert body["inputs"][0]["label"] == "USBマイク"

        status, body = _read_json(
            base_url + "/api/config",
            "PUT",
            {"values": {"audio.output_volume": 45}},
            "secret",
        )
        assert status == 200
        assert body["saved"] is True
        assert body["restart_required"] is True
        assert body["runner_restart_required"] is False
        assert body["changed"] == ["audio.output_volume"]
        assert "エージェントランナー" not in body["message"]
    finally:
        server.stop()

    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["audio"]["output_volume"] == 45


def test_dashboard_event_api_calls_handler():
    """外部イベントAPIは状態更新後にイベントハンドラーを呼ぶ。"""
    calls = []

    def handle_event(payload, response):
        calls.append((payload, response))

    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"), DashboardHandlers(event=handle_event))
    server.start()
    url = f"http://{server.address[0]}:{server.address[1]}/api/events"
    try:
        status, body = _read_json(url, "POST", {"type": "notification", "title": "予定", "speak": True}, "secret")
    finally:
        server.stop()

    assert status == 201
    assert body["id"]
    assert calls == [({"type": "notification", "title": "予定", "speak": True}, body)]


def test_dashboard_server_rejects_invalid_token():
    """外部イベントAPIはBearer認証なしで更新できない。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    url = f"http://{server.address[0]}:{server.address[1]}/api/events"
    try:
        try:
            _read_json(url, "POST", {"type": "notification", "title": "テスト"})
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("認証エラーになりませんでした")
    finally:
        server.stop()


def test_dashboard_state_supports_overlay():
    """オーバーレイの表示状態を設定・消去できる。"""
    state = DashboardState()

    # 初期状態
    snapshot = state.snapshot()
    assert snapshot["overlay"]["active"] is False
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "conversation"
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "notifications"

    # 右スロットへ重ねて表示する
    state.push_overlay(
        "right",
        OverlayContent("map", "周辺地図", "地図テスト", "http://127.0.0.1/map", {"lat": 35.6, "lng": 139.6}),
    )
    snapshot = state.snapshot()
    assert snapshot["overlay"]["active"] is True
    assert snapshot["overlay"]["type"] == "map"
    assert snapshot["overlay"]["title"] == "周辺地図"
    assert snapshot["overlay"]["content"] == "地図テスト"
    assert snapshot["overlay"]["url"] == "http://127.0.0.1/map"
    assert snapshot["overlay"]["options"] == {"lat": 35.6, "lng": 139.6}
    assert len(snapshot["slot_stacks"]["right"]) == 2
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "map"

    state.pop_overlay("right")
    snapshot = state.snapshot()
    assert snapshot["overlay"]["active"] is False
    assert len(snapshot["slot_stacks"]["right"]) == 1

    # 新仕様スロットスタックの直接テスト
    state.push_overlay("center", OverlayContent("map", "中央地図", url="http://map"))
    snapshot = state.snapshot()
    assert len(snapshot["slot_stacks"]["center"]) == 2
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "map"
    assert snapshot["slot_stacks"]["center"][-1]["title"] == "中央地図"

    # スロット入れ替え
    state.swap_slots()
    snapshot = state.snapshot()
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "notifications"
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "map"
    assert snapshot["slot_stacks"]["right"][-1]["title"] == "中央地図"

    # スロットPop
    state.pop_overlay("right")
    snapshot = state.snapshot()
    assert len(snapshot["slot_stacks"]["right"]) == 1
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "conversation"  # swapしたので底はconversation


def test_apply_event_supports_overlay():
    """外部イベントAPIを介してオーバーレイの表示・消去イベントを適用できる。"""
    state = DashboardState()

    # overlayイベントの適用 (target_slot 省略時は right)
    apply_event(state, {
        "type": "overlay",
        "overlay_type": "markdown",
        "title": "タスクリスト",
        "content": "# タスクリスト\n- [ ] 開発",
        "url": "/static/reader.html",
        "options": {"foo": "bar"}
    })
    snapshot = state.snapshot()
    assert snapshot["overlay"]["active"] is True
    assert snapshot["overlay"]["type"] == "markdown"
    assert snapshot["overlay"]["title"] == "タスクリスト"
    assert snapshot["overlay"]["content"] == "# タスクリスト\n- [ ] 開発"
    assert snapshot["overlay"]["url"] == "/static/reader.html"
    assert snapshot["overlay"]["options"] == {"foo": "bar"}
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "markdown"

    # target_slot="center" での overlay イベントの適用
    apply_event(state, {
        "type": "overlay",
        "target_slot": "center",
        "overlay_type": "map",
        "title": "中央地図",
        "url": "http://map"
    })
    snapshot = state.snapshot()
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "map"

    # replace_top 付きの overlay イベントは同じスロットの最前面を差し替える
    apply_event(state, {
        "type": "overlay",
        "target_slot": "center",
        "overlay_type": "nav",
        "title": "ナビ",
        "url": "/static/nav.html?zoom=14",
        "replace_top": True,
    })
    snapshot = state.snapshot()
    assert len(snapshot["slot_stacks"]["center"]) == 2
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "nav"
    assert snapshot["slot_stacks"]["center"][-1]["url"] == "/static/nav.html?zoom=14"

    # swap_slots イベントの適用
    apply_event(state, {"type": "swap_slots"})
    snapshot = state.snapshot()
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "markdown"
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "nav"

    # clear_overlay イベントの適用 (centerスロットをpop)
    apply_event(state, {"type": "clear_overlay", "target_slot": "center"})
    snapshot = state.snapshot()
    # centerは notifications が pop できないのでそのまま
    assert snapshot["slot_stacks"]["center"][-1]["type"] == "notifications"

    # clear_overlay イベントの適用 (rightスロットをpop)
    apply_event(state, {"type": "clear_overlay", "target_slot": "right"})
    snapshot = state.snapshot()
    assert snapshot["slot_stacks"]["right"][-1]["type"] == "conversation"  # 地図が消えてデフォルトに戻る
    assert snapshot["overlay"]["active"] is False


def test_dashboard_server_serves_static_files():
    """/static/* 経由でパッケージ内の静的ファイルを返せる。"""
    state = DashboardState()
    server = DashboardServer(state, DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        # reader.html を取得してみる
        with urlopen(base_url + "/static/reader.html", timeout=2) as response:
            assert response.headers["Content-Type"] == "text/html; charset=utf-8"
            html = response.read().decode("utf-8")
            assert "Markdown Reader" in html

        # map.html を取得してみる
        with urlopen(base_url + "/static/map.html", timeout=2) as response:
            assert response.headers["Content-Type"] == "text/html; charset=utf-8"
            html = response.read().decode("utf-8")
            assert "Map Viewer" in html
            assert "current-location-marker" in html
            assert "destination-marker" in html
            assert "bindTooltip" in html
            assert "labelMode" in html
            assert "label_mode" in html

        # nav.html を取得してみる
        with urlopen(base_url + "/static/nav.html", timeout=2) as response:
            assert response.headers["Content-Type"] == "text/html; charset=utf-8"
            html = response.read().decode("utf-8")
            assert "Navigation Map" in html
            assert "現在地追従中" in html
            assert 'params.get("orientation")' in html
            assert "進行方向" in html
            assert "/api/location" in html

        # 存在しないファイルは404
        with pytest.raises(HTTPError) as exc:
            urlopen(base_url + "/static/nonexistent.html", timeout=2)
        assert exc.value.code == 404

        # ディレクトリトラバーサルのガードテスト
        with pytest.raises(HTTPError) as exc:
            urlopen(base_url + "/static/../server.py", timeout=2)
        assert exc.value.code == 403
    finally:
        server.stop()


def test_parse_nmea_location_from_rmc():
    """RMC文から現在地、速度、進行方向を取り出せる。"""
    location = parse_nmea_location("$GPRMC,054543.20,A,3713.69073,N,13950.85569,E,26.529,242.71,120626,,,D*57")

    assert location is not None
    assert location["available"] is True
    assert location["lat"] == pytest.approx(37.2281788)
    assert location["lng"] == pytest.approx(139.8475948)
    assert location["speed_kmh"] == 49.1
    assert location["course"] == 242.71


def test_parse_gpsd_tpv():
    """gpsdのTPV JSONから現在地を取り出せる。"""
    location = parse_gpsd_tpv(
        '{"class":"TPV","mode":3,"lat":37.110871441,"lon":139.720415378,"speed":0.029,"track":347.2306}'
    )

    assert location is not None
    assert location["available"] is True
    assert location["lat"] == pytest.approx(37.110871441)
    assert location["lng"] == pytest.approx(139.720415378)
    assert location["speed_kmh"] == 0.1
    assert location["course"] == 347.2306


def test_parse_remote_location_from_car_logger_latest():
    """カーロガーの /api/latest レスポンスを現在地形式へ変換できる。"""
    location = parse_remote_location(
        {
            "point": {
                "lat": 37.110871441,
                "lon": 139.720415378,
                "speed_kmh": 12.3,
                "course": 242.7,
                "recorded_at": "2026-06-12T12:34:56+09:00",
            }
        }
    )

    assert location["available"] is True
    assert location["lat"] == pytest.approx(37.110871441)
    assert location["lng"] == pytest.approx(139.720415378)
    assert location["speed_kmh"] == 12.3
    assert location["course"] == 242.7
    assert location["updated_at"] == "2026-06-12T12:34:56+09:00"
    assert location["source"] == "remote"


def test_parse_remote_location_from_car_logger_gps():
    """カーロガーの /gps レスポンスを現在地形式へ変換できる。"""
    location = parse_remote_location(
        {
            "has_fix": True,
            "lat": 35.681236,
            "lon": 139.767125,
            "speed_kmh": 0.0,
            "last_fix_at": "2026-06-12T22:09:08+00:00",
        }
    )

    assert location["available"] is True
    assert location["lat"] == pytest.approx(35.681236)
    assert location["lng"] == pytest.approx(139.767125)
    assert location["speed_kmh"] == 0.0
    assert location["updated_at"] == "2026-06-12T22:09:08+00:00"
    assert location["source"] == "remote"
    assert location["has_fix"] is True


def test_dashboard_server_serves_location(monkeypatch, tmp_path):
    """GPSデバイス相当のNMEAファイルから現在地APIを返せる。"""
    monkeypatch.setattr(dashboard_location, "read_gpsd_location", lambda timeout_seconds=1.2: {"available": False, "error": "gpsdなし"})
    gps_file = tmp_path / "gps.nmea"
    gps_file.write_text(
        "$GPRMC,054543.20,A,3713.69073,N,13950.85569,E,26.529,242.71,120626,,,D*57\n",
        encoding="ascii",
    )
    state = DashboardState()
    server = DashboardServer(state, DashboardServerConfig("127.0.0.1", 0, "secret", location=LocationSource(gps_device_path=gps_file)))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        _, payload = _read_json(base_url + "/api/location")
    finally:
        server.stop()

    assert payload["available"] is True
    assert payload["lat"] == pytest.approx(37.2281788)
    assert payload["lng"] == pytest.approx(139.8475948)


def test_dashboard_server_serves_remote_location(monkeypatch):
    """リモートGPS設定時は指定URLから現在地を返す。"""
    calls = []

    def fake_read_location(provider, device_path, remote_url, timeout_seconds, remote_token=""):
        calls.append((provider, remote_url, timeout_seconds, remote_token))
        return {
            "available": True,
            "lat": 35.0,
            "lng": 139.0,
            "updated_at": "2026-06-12T12:34:56+09:00",
        }

    monkeypatch.setattr(page_routes, "read_location", fake_read_location)
    state = DashboardState()
    server = DashboardServer(state, DashboardServerConfig("127.0.0.1", 0, "secret", location=LocationSource(provider="remote", remote_url="http://example.test/gps", remote_timeout_seconds=1.5)))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        _, payload = _read_json(base_url + "/api/location")
    finally:
        server.stop()

    assert payload["available"] is True
    assert payload["lat"] == 35.0
    assert calls == [("remote", "http://example.test/gps", 1.5, "")]


def test_dashboard_state_center_alert_for_center_display():
    """display=center の通知は中央アラート状態を更新し、clearで消える。"""
    state = DashboardState()
    state.add_notification("ご飯だよ", "食卓へどうぞ", source="kitchen", look=NotificationLook(display="center", duration_seconds=30))

    snapshot = state.snapshot()
    assert snapshot["center_alert"]["active"] is True
    assert snapshot["center_alert"]["title"] == "ご飯だよ"
    assert snapshot["center_alert"]["duration_seconds"] == 30
    # 通知履歴にも display / duration_seconds が入る
    assert snapshot["notifications"][0]["display"] == "center"

    state.clear_center_alert()
    assert state.snapshot()["center_alert"]["active"] is False


def test_dashboard_state_toast_display_keeps_center_alert_inactive():
    """既定の toast 通知では中央アラートは表示されない。"""
    state = DashboardState()
    state.add_notification("メール", "新着があります", source="mail")

    snapshot = state.snapshot()
    assert snapshot["center_alert"]["active"] is False
    assert snapshot["notifications"][0]["display"] == "toast"


def test_apply_event_notification_supports_center_and_clear():
    """通知イベントの display=center と clear_center_alert を扱える。"""
    state = DashboardState()
    apply_event(state, {
        "type": "notification",
        "title": "全員集合",
        "text": "リビングへ",
        "display": "center",
        "duration_seconds": 15,
        "target": "living",  # 宛先ラベルは受理して無視する
    })
    assert state.snapshot()["center_alert"]["active"] is True

    apply_event(state, {"type": "clear_center_alert"})
    assert state.snapshot()["center_alert"]["active"] is False


def test_apply_event_notification_rejects_invalid_display_and_duration():
    """不正な display や負の duration_seconds は拒否する。"""
    state = DashboardState()
    with pytest.raises(ValueError):
        apply_event(state, {"type": "notification", "title": "x", "display": "banner"})
    with pytest.raises(ValueError):
        apply_event(state, {"type": "notification", "title": "x", "duration_seconds": -1})
    with pytest.raises(ValueError):
        apply_event(state, {"type": "notification", "title": "x", "duration_seconds": "soon"})


def test_dashboard_upload_stores_and_serves_image(tmp_path):
    """通知画像をアップロードして保存・配信できる。"""
    upload_dir = tmp_path / "uploads"
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", uploads=UploadStore(directory=upload_dir, keep=2)))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        request = Request(
            base_url + "/api/uploads",
            data=b"\xff\xd8\xff\xd9",
            headers={"Content-Type": "image/jpeg", "Authorization": "Bearer secret"},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            assert response.status == 201
            url = json.loads(response.read())["url"]
        assert url.startswith("/uploads/") and url.endswith(".jpg")

        with urlopen(base_url + url, timeout=2) as response:
            assert response.status == 200
            assert response.read() == b"\xff\xd8\xff\xd9"

        # パストラバーサルは拒否する
        try:
            urlopen(base_url + "/uploads/..%2Fsecret", timeout=2)
        except HTTPError as exc:
            assert exc.code in (403, 404)
        else:
            raise AssertionError("パストラバーサルを拒否しませんでした")
    finally:
        server.stop()


def test_dashboard_upload_requires_token_and_valid_type(tmp_path):
    """アップロードはBearer認証と画像MIMEを必須とする。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", uploads=UploadStore(directory=tmp_path / "uploads")))
    server.start()
    url = f"http://{server.address[0]}:{server.address[1]}/api/uploads"
    try:
        # 認証なし
        request = Request(url, data=b"x", headers={"Content-Type": "image/png"}, method="POST")
        try:
            urlopen(request, timeout=2)
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("認証エラーになりませんでした")

        # 非対応のContent-Type
        request = Request(
            url,
            data=b"x",
            headers={"Content-Type": "text/plain", "Authorization": "Bearer secret"},
            method="POST",
        )
        try:
            urlopen(request, timeout=2)
        except HTTPError as exc:
            assert exc.code == 400
        else:
            raise AssertionError("不正な形式を拒否しませんでした")
    finally:
        server.stop()


def test_prune_uploads_keeps_newest(tmp_path):
    """アップロード画像は新しい順に keep 件だけ残す。"""
    for index in range(4):
        path = tmp_path / f"{index}.jpg"
        path.write_bytes(b"data")
        os.utime(path, (index, index))
    prune_uploads(tmp_path, keep=2)
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert remaining == ["2.jpg", "3.jpg"]


def test_dashboard_view_key_guards_read_endpoints():
    """閲覧キー設定時は画面・状態・SSEなど閲覧系に認証を要求する。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", view=DashboardView(view_key="viewkey")))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        # キーなしはページも状態APIも拒否する
        for path in ("/", "/api/state"):
            try:
                urlopen(base_url + path, timeout=2)
            except HTTPError as exc:
                assert exc.code == 401
            else:
                raise AssertionError(f"{path} が認証なしで閲覧できました")

        # 誤ったキーも拒否する
        try:
            urlopen(base_url + "/?key=wrong", timeout=2)
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("誤ったキーで閲覧できました")

        # ヘルスチェックは常に開放する
        status, _ = _read_json(base_url + "/api/health")
        assert status == 200

        # 正しいキー付きはHTMLとCookieを返す
        with urlopen(base_url + "/?key=viewkey", timeout=2) as response:
            assert response.status == 200
            cookie_header = response.headers.get("Set-Cookie", "")
            assert "argos_view_key=viewkey" in cookie_header
            assert "HttpOnly" in cookie_header
            assert "ARGOS Dashboard" in response.read().decode("utf-8")

        # 発行済みCookieだけで状態APIを読める
        request = Request(base_url + "/api/state", headers={"Cookie": "argos_view_key=viewkey"})
        with urlopen(request, timeout=2) as response:
            assert response.status == 200

        # Bearerトークンでも閲覧できる（スクリプト用）
        status, _ = _read_json(base_url + "/api/state", token="secret")
        assert status == 200
    finally:
        server.stop()


def test_dashboard_without_view_key_stays_open():
    """閲覧キー未設定なら従来通り認証なしで閲覧できる。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        with urlopen(base_url + "/", timeout=2) as response:
            assert response.status == 200
            assert response.headers.get("Set-Cookie") is None
        status, _ = _read_json(base_url + "/api/state")
        assert status == 200
    finally:
        server.stop()


@pytest.mark.parametrize(
    "path, cookie, layout",
    [
        ("/?layout=sp", "", "sp"),
        ("/?layout=standard", "argos_layout=sp", "standard"),
        ("/?layout=SP", "", "sp"),
        ("/?layout=foo", "argos_layout=sp", "sp"),
        ("/?layout=", "", "standard"),
        ("/", "argos_layout=sp", "sp"),
    ],
)
def test_dashboard_root_layout_query_overrides_cookie(path, cookie, layout):
    """?layout=で指定したレイアウトがCookieより優先される。不明な値は無視してCookieと既定値に従う。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    try:
        request = Request(f"http://{server.address[0]}:{server.address[1]}{path}", headers={"Cookie": cookie} if cookie else {})
        with urlopen(request, timeout=2) as response:
            html = response.read().decode("utf-8")
        assert f'data-layout="{layout}"' in html
    finally:
        server.stop()


def test_dashboard_root_layout_query_grid_redirects():
    """?layout=gridはGrid表示へ転送する。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    try:
        connection = HTTPConnection(*server.address, timeout=2)
        connection.request("GET", "/?layout=grid")
        response = connection.getresponse()
        assert response.status == 303 and response.getheader("Location") == "/grid"
        connection.close()
    finally:
        server.stop()


@pytest.mark.parametrize("cookie,hint,explicit,expected", [
    ("standard", "sp", "", "standard"),
    ("sp", "standard", "", "sp"),
    ("grid", "sp", "", "grid"),
    ("", "sp", "", "sp"),
    ("", "grid", "", "grid"),
    ("", "unknown", "", "standard"),
    ("standard", "sp", "grid", "grid"),
    ("grid", "sp", "standard", "standard"),
])
def test_saved_layout_survives_server_restart(cookie, hint, explicit, expected):
    """再起動しても手動選択を復元し、自動配置は未選択時だけ使う。"""
    for _ in range(2):
        server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
        server.start()
        try:
            connection = HTTPConnection(*server.address, timeout=2)
            path = f"/?startup_layout={hint}&layout={explicit}"
            connection.request("GET", path, headers={"Cookie": f"argos_layout={cookie}"} if cookie else {})
            response = connection.getresponse()
            body = response.read().decode()
            if expected == "grid":
                assert response.status == 303 and response.getheader("Location") == "/grid"
            else:
                assert response.status == 200 and f'data-layout="{expected}"' in body
            connection.close()
        finally:
            server.stop()


@pytest.mark.parametrize("seconds, expected", [(None, "8.0"), (12.5, "12.5"), (0, "0")])
def test_dashboard_injects_sp_notice_seconds(seconds, expected):
    """SP表示で通知欄を自動で開く秒数を、設定値のまま画面へ埋め込む（未指定は8秒、0は無効）。"""
    view = DashboardView() if seconds is None else DashboardView(sp_notice_seconds=seconds)
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", view=view))
    server.start()
    try:
        with urlopen(f"http://{server.address[0]}:{server.address[1]}/sp", timeout=2) as response:
            html = response.read().decode("utf-8")
    finally:
        server.stop()
    assert f"seconds: Number({expected})" in html
    assert "__ARGOS_" not in html


def test_dashboard_sp_notice_popup_is_wired_only_for_sp_layout():
    """通知欄の自動表示は、SP表示のときだけ呼び出し、利用者の操作で自動では閉じなくする。"""
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret"))
    server.start()
    try:
        with urlopen(f"http://{server.address[0]}:{server.address[1]}/static/sp_notice_popup.js", timeout=2) as response:
            assert response.headers["Content-Type"].startswith(("text/javascript", "application/javascript"))
            script = response.read().decode("utf-8")
        with urlopen(f"http://{server.address[0]}:{server.address[1]}/sp", timeout=2) as response:
            html = response.read().decode("utf-8")
    finally:
        server.stop()
    assert "class NoticePopup" in script and "function shouldPopup" in script
    assert '<script src="/static/sp_notice_popup.js"></script>' in html
    # 一覧の描画が済んでから開く（描画より前に例外が出ても、一覧が更新されないままにならないように）。
    assert html.index("previousNotifications = nextNotifications;") < html.index("spNoticePopup.update(state.notifications);")
    assert 'if (dashboardLayout === "sp") {\n        spNoticePopup.update(state.notifications);' in html
    assert "spNoticePopup.takeOver();" in html
    assert 'document.getElementById("slot-right").addEventListener(eventName' in html
    # バッジは大きく、動きを減らす設定では止める。
    assert "min-width: 28px" in html and "sp-notification-pulse" in html
    assert "prefers-reduced-motion: reduce" in html


def test_notification_listener_receives_external_and_error_notifications():
    """通知が追加されたら、登録した関数が、追加された通知のコピーを受け取る。"""
    state = DashboardState()
    received = []
    state.add_notification_listener(received.append)

    notification_id = state.add_notification("会議", "3時から", source="Slack", look=NotificationLook(priority="normal"))
    error_id = state.add_error_notification("文字起こし", "失敗")
    received[0]["title"] = "書き換えても本体に影響しない"

    assert [item["id"] for item in received] == [notification_id, error_id]
    assert received[1]["priority"] == "high" and received[1]["title"] == "文字起こし エラー"
    assert state.snapshot()["notifications"][0]["title"] == "会議"


def test_duplicate_error_notification_is_not_announced_twice():
    """直前と同じ内容のエラーは、追加されないので、受け取る関数も呼ばれない。"""
    state = DashboardState()
    received = []
    state.add_notification_listener(received.append)

    state.add_error_notification("音声合成", "同じ")
    state.add_error_notification("音声合成", "同じ")

    assert len(received) == 1


def test_notification_listener_error_does_not_break_adding():
    """受け取る関数が例外を出しても、通知は追加され、ほかの関数も呼ばれる。"""
    state = DashboardState()
    received = []

    def broken(_notice):
        """失敗する受け取り先。"""
        raise RuntimeError("失敗")

    state.add_notification_listener(broken)
    state.add_notification_listener(received.append)

    notification_id = state.add_notification("会議", "本文")

    assert [item["id"] for item in received] == [notification_id]
    assert len(state.snapshot()["notifications"]) == 1


def test_add_notification_keeps_speech_fields_only_when_given():
    """読み上げ用の題名と本文は、指定したときだけ通知に含める。"""
    state = DashboardState()
    received = []
    state.add_notification_listener(received.append)
    state.add_notification("通知", "本文")
    state.add_notification("#雑談", "長い本文", source="Slack", speech=NotificationSpeech(title="雑談", text="要約"))
    assert "speech_text" not in received[0] and "speech_title" not in received[0]
    assert received[1]["speech_title"] == "雑談" and received[1]["speech_text"] == "要約"


def _css_rule(html: str, selector: str) -> str:
    """HTMLのstyleから、指定したセレクターの宣言部分を取り出す。"""
    import re

    match = re.search(r"\n\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", html)
    assert match, selector
    return match.group(1)


def test_settings_modal_scrolls_when_screen_is_short():
    """画面の縦幅が狭くても、設定モーダルが画面に収まり、中身だけスクロールできる。"""
    from importlib.resources import files

    html = files("argos.services.dashboard.static").joinpath("dashboard.html").read_text(encoding="utf-8")
    assert "max-height: 100%" in _css_rule(html, ".settings-modal-content")
    body = _css_rule(html, ".settings-modal-body")
    assert "overflow-y: auto" in body and "min-height: 0" in body
    assert "flex-shrink: 0" in _css_rule(html, ".settings-modal-header")
    assert "flex-shrink: 0" in _css_rule(html, ".settings-row")


def test_config_save_reports_runner_restart_for_agent_settings(tmp_path):
    """エージェント関係の設定を変えたら、エージェントランナーの再起動も必要だと知らせる。"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text("agents:\n  codex:\n    model: old\naudio:\n  output_volume: 70\n", encoding="utf-8")
    server = DashboardServer(DashboardState(), DashboardServerConfig("127.0.0.1", 0, "secret", config_path=config_path))
    server.start()
    base_url = f"http://{server.address[0]}:{server.address[1]}"
    try:
        status, body = _read_json(
            base_url + "/api/config", "PUT", {"values": {"agents.codex.model": "new", "audio.output_volume": 70}}, "secret"
        )
    finally:
        server.stop()
    assert status == 200
    assert body["runner_restart_required"] is True
    assert body["changed"] == ["agents.codex.model"]
    assert "エージェントランナーの再起動も必要" in body["message"]


def test_settings_page_has_restart_button():
    """本体設定の画面に、確認つきの再起動ボタンと、戻ってくるのを待つ処理がある。"""
    from importlib.resources import files

    html = files("argos.services.dashboard.static").joinpath("settings.html").read_text(encoding="utf-8")
    assert '<button id="restart" type="button" data-confirm="false">ARGOSを再起動</button>' in html
    assert 'JSON.stringify({action: "restart_argos"})' in html
    assert "もう一度押すと再起動" in html
    assert "async function waitForRestart()" in html


def test_has_unread_slot_by_name():
    """名前で、未読の応答があるスロットか調べられる。"""
    state = DashboardState()
    state.set_slots([("Claude", "claude"), ("Codex", "codex")])
    assert state.has_unread_slot("Claude") is False
    state.set_slot_unread("Claude", "claude", True)
    assert state.has_unread_slot("Claude") is True
    assert state.has_unread_slot("Codex") is False
    assert state.has_unread_slot("存在しない") is False


def test_clear_overlay_all_layers_removes_stacked_overlays():
    """all_layers なら、重なった表示を1回ですべて消す。指定がなければ一番上だけ消す。"""
    state = DashboardState()
    for title in ("1枚目", "2枚目"):
        state.push_overlay("center", OverlayContent("html", title, url="/static/rain_radar.html"))
        state.push_overlay("right", OverlayContent("markdown", title, content="x"))
    apply_event(state, {"type": "clear_overlay", "target_slot": "center"})
    assert state.snapshot()["slot_stacks"]["center"][-1]["title"] == "1枚目"

    apply_event(state, {"type": "clear_overlay", "target_slot": "all", "all_layers": True})
    snapshot = state.snapshot()
    assert len(snapshot["slot_stacks"]["center"]) == 1
    assert len(snapshot["slot_stacks"]["right"]) == 1
    assert snapshot["overlay"]["active"] is False

    # all_layers は真偽値の true だけ受け付ける（文字列は一番上だけ消す扱い）。
    for title in ("1枚目", "2枚目"):
        state.push_overlay("center", OverlayContent("html", title, url="/x"))
    apply_event(state, {"type": "clear_overlay", "target_slot": "center", "all_layers": "yes"})
    assert state.snapshot()["slot_stacks"]["center"][-1]["title"] == "1枚目"


def test_send_overlay_clear_all_payload():
    """send_overlay.py の clear は、all のときだけ all_layers を付ける。"""
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "skills/dashboard-overlay/scripts/send_overlay.py"
    spec = importlib.util.spec_from_file_location("send_overlay_for_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["send_overlay_for_test"] = module
    spec.loader.exec_module(module)

    class Args:
        """build_payload に渡す引数の代わり。"""

        type = "clear"
        target_slot = "all"

    assert module.build_payload(Args) == {"type": "clear_overlay", "target_slot": "all", "all_layers": True}
    Args.target_slot = "center"
    assert module.build_payload(Args) == {"type": "clear_overlay", "target_slot": "center"}
