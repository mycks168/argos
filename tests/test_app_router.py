"""ARGOS 本体と高速振り分け（ツールで片付けばエージェントを呼ばない）のつなぎ込みのテスト。"""

from __future__ import annotations

import dataclasses
import datetime
import threading

from test_app import _patch_app, _settings

from argos.config.loading import load_settings
from argos.core.agent_prompt import format_local_turns, relative_time
from argos.core.app import ArgosApp
from argos.core.terminal_turn_request import TurnRequest
from argos.router.fast_router import RouteDecision
from argos.router.tool_spec import ToolError, ToolResult, ToolSpec


class FakeRouter:
    """FastRouter の偽物。決めた結果を返す。"""

    def __init__(self, decision: RouteDecision, safety: str = "display", missing: bool = False):
        """返す判断と、ツールの安全の段階を保持する。"""
        self.decision = decision
        self.safety = safety
        self.missing = missing
        self.asked: list[str] = []
        self.done = threading.Event()

    def decide(self, text):
        """判断を返す。"""
        self.asked.append(text)
        self.done.set()
        return self.decision

    def spec(self, name):
        """ツールの定義を返す。"""
        if self.missing:
            raise ToolError("ありません")
        return ToolSpec(name=name, description="x", command=("x",), reply="x", source=None, safety=self.safety)


class FakeRegistry:
    """ToolRegistry の偽物。実行を記録して決めた結果を返す。"""

    def __init__(self, result: ToolResult | None = None, error: Exception | None = None):
        """返す結果か例外を保持する。"""
        self.result = result
        self.error = error
        self.ran: list[tuple[str, dict]] = []

    def run(self, name, args=None, *, undo=False):
        """実行を記録する。"""
        self.ran.append((name, dict(args or {})))
        if self.error is not None:
            raise self.error
        return self.result


def _app(monkeypatch, router, registry=None, mode="active", history_limit=5):
    """振り分けを使う ARGOS を作る。"""
    _patch_app(monkeypatch)
    monkeypatch.setattr("argos.core.app.build_fast_router", lambda _settings, _registry: router)
    if registry is not None:
        monkeypatch.setattr("argos.core.app.build_tool_registry", lambda _settings: registry)
    return ArgosApp(dataclasses.replace(_settings(), router_mode=mode, router_history_limit=history_limit))


def _messages(app, role):
    """ダッシュボードの会話のうち、指定の役割の本文を返す。"""
    return [m["text"] for m in app._dashboard_state.snapshot()["messages"] if m.get("role") == role]


def test_active_tool_handles_turn_without_agent(monkeypatch, capsys):
    """ツールで片付いたら、エージェントを呼ばずに結果を読み上げ、最初の返事は捨てる。"""
    router = FakeRouter(RouteDecision("map_zoom", {"direction": "in"}))
    registry = FakeRegistry(ToolResult("map_zoom", True, "地図を拡大したよ。", 0))
    app = _app(monkeypatch, router, registry)
    discarded = []

    app._voice_turn.handle_text("地図拡大して", first_reply=lambda: "見てみるね。", discard_first_reply=lambda: discarded.append(1))

    assert app._agent.asked == []
    assert registry.ran == [("map_zoom", {"direction": "in"})]
    assert discarded == [1]
    assert "ARGOS> 地図を拡大したよ。" in capsys.readouterr().out
    assert _messages(app, "user")[-1] == "地図拡大して"
    assert _messages(app, "assistant")[-1] == "地図を拡大したよ。"


def _terminal_turn(app, text, **options):
    """端末からの発話を進め、イベントを全部返す。"""
    return list(app._terminal_turns.run(TurnRequest(None, text, **options)))


def _zoom_app(monkeypatch):
    """どの発話も地図の拡大で片付ける ARGOS と、母艦で読み上げた文の記録を作る。"""
    router = FakeRouter(RouteDecision("map_zoom", {"direction": "in"}))
    app = _app(monkeypatch, router, FakeRegistry(ToolResult("map_zoom", True, "地図を拡大したよ。", 0)))
    spoken = []
    monkeypatch.setattr(app._speech, "speak_status", spoken.append)
    return app, router, spoken


def test_terminal_turn_is_answered_by_tool(monkeypatch):
    """端末からの発話もツールで片付け、返事を端末へ文と声で返す。母艦では鳴らさず、待ちの声かけもしない。"""
    app, _, spoken = _zoom_app(monkeypatch)
    synthesized = []

    def synthesize(deltas, _slot_key):
        """渡された文を残し、文と声を返す。"""
        for delta in deltas:
            synthesized.append(delta)
            yield "text", delta
            yield "audio", b"WAV"

    monkeypatch.setattr(app._speech, "synthesize_response_stream", synthesize)
    waited = []

    events = _terminal_turn(app, "地図拡大して", first_reply=lambda: waited.append(1))

    assert [event["event"] for event in events] == ["transcript", "text", "audio", "done"]
    assert events[-1]["text"] == "地図を拡大したよ。"
    assert (app._agent.asked, spoken, waited, synthesized) == ([], [], [], ["地図を拡大したよ。"])
    assert _messages(app, "user") == ["地図拡大して"] and _messages(app, "assistant") == ["地図を拡大したよ。"]


def test_terminal_agent_request_gets_local_turns(monkeypatch):
    """端末でツールが片付けた会話も、次にエージェントへ頼むときに会話履歴として付ける。"""
    app, router, _ = _zoom_app(monkeypatch)
    _terminal_turn(app, "地図拡大して", want_audio=False)
    router.decision = RouteDecision(None, reason="agent")
    _terminal_turn(app, "さっきの続きだけど", want_audio=False)
    assert app._agent.asked[0].startswith("（前の会話：") and app._agent.asked[0].endswith("さっきの続きだけど")


def test_terminal_turn_addressed_to_agent_skips_tools(monkeypatch):
    """相手のエージェントを選んで送った発話は振り分けず、ARGOS だけで済ませた会話も付けない。"""
    app, router, _ = _zoom_app(monkeypatch)
    app._local_turns.add("前の発話", "前の返事")
    slot = (app._agent.current_name, app._agent.current_provider)
    list(app._terminal_gateway.process_turn(text="地図拡大して", want_audio=False, slot_name=slot[0], slot_provider=slot[1]))
    assert router.asked == [] and app._agent.asked == ["地図拡大して"]

    events = list(app._terminal_gateway.process_assist_turn(None, "地図拡大して", False, slot))
    assert events[-1]["text"] == "地図を拡大したよ。" and app._agent.asked == ["地図拡大して"]


class SwitchingRegistry(FakeRegistry):
    """実行すると、スロット切り替えのツールと同じ口でスロットを切り替える偽物。"""

    app: ArgosApp

    def run(self, name, args=None, *, undo=False):
        """未読を残して切り替える。"""
        self.app._terminal_gateway.select_slot("次", "antigravity", keeps_unread=True)
        return super().run(name, args, undo=undo)


def _switching_app(monkeypatch, unread=""):
    """どの発話も「次」への切り替えで片付ける ARGOS を作る。"""
    registry = SwitchingRegistry(ToolResult("slot_select", True, "次に切り替えたよ。", 0))
    app = _app(monkeypatch, FakeRouter(RouteDecision("slot_select", {"name": "次"})), registry)
    registry.app = app
    if unread:
        app._pending_slot_speech.put("antigravity\0次", unread)
    return app


def _slot_messages(app, name, provider):
    """指定スロットの履歴の本文を返す。"""
    return [message["text"] for message in app._dashboard_state.slot_messages(name, provider)]


def test_terminal_slot_switch_answers_then_reads_unread(monkeypatch):
    """端末で切り替えを頼むと、切り替え先・返事・未読の順に返し、返事を元のスロットの未読にしない。"""
    app = _switching_app(monkeypatch, unread="未読の回答")

    events = _terminal_turn(app, "次にして", want_audio=False)

    assert [event["event"] for event in events] == ["transcript", "slot", "text", "text", "done"]
    assert events[1]["current"]["name"] == "次"
    assert events[-1]["text"] == "次に切り替えたよ。\n未読の回答"
    assert _slot_messages(app, "作業", "codex") == ["次にして", "次に切り替えたよ。"]
    assert app._pending_responses.take() == "" and app._agent.asked == []


def test_terminal_slot_switch_speaks_on_the_terminal(monkeypatch):
    """声を求めた端末には、切り替え先を知らせたあとで返事の声を送る。未読がなければ返事だけ。"""
    app = _switching_app(monkeypatch)
    events = _terminal_turn(app, "次にして")
    assert [event["event"] for event in events] == ["transcript", "slot", "text", "audio", "done"]
    assert events[-1]["text"] == "次に切り替えたよ。"


def test_mothership_slot_switch_reads_unread_after_reply(monkeypatch):
    """母艦で頼むと、返事を元のスロットの履歴に残し、読み上げたあとで切り替え先の未読を読み始める。"""
    app = _switching_app(monkeypatch)
    order = []
    monkeypatch.setattr(app._speech, "speak_status", order.append)
    monkeypatch.setattr(app._pending_responses, "_current_slot_key", lambda: order.append("未読を探す") or "")
    app._voice_turn.handle_text("次にして")
    assert order == ["次に切り替えたよ。", "未読を探す", "未読を探す"]
    assert _slot_messages(app, "作業", "codex")[-1] == "次に切り替えたよ。"


def test_local_turns_are_prepended_to_next_agent_request(monkeypatch):
    """ARGOSだけで済ませた会話は、次にエージェントへ頼むとき時刻付きの会話履歴として付け、1回で消す。"""
    router = FakeRouter(RouteDecision("map_zoom", {"direction": "in"}))
    registry = FakeRegistry(ToolResult("map_zoom", True, "地図を拡大したよ。", 0))
    app = _app(monkeypatch, router, registry)
    app._voice_turn.handle_text("地図拡大して")

    router.decision = RouteDecision(None, reason="agent")
    app._voice_turn.handle_text("さっきの続きだけど")
    app._voice_turn.handle_text("もう一つ")

    first, second = app._agent.asked
    assert first.startswith("（前の会話：\n- ")
    assert "利用者「地図拡大して」 ARGOS「地図を拡大したよ。」" in first
    assert first.endswith("）\nさっきの続きだけど")
    assert "振り分け" not in first  # エージェントには振り分けのことを言わない
    assert second == "もう一つ"


def test_local_turns_are_limited(monkeypatch):
    """付ける会話は新しいものから設定の件数まで。0なら付けない。"""
    registry = FakeRegistry(ToolResult("map_zoom", True, "拡大したよ。", 0))
    app = _app(monkeypatch, FakeRouter(RouteDecision("map_zoom", {"direction": "in"})), registry, history_limit=2)
    for index in range(4):
        app._voice_turn.handle_text(f"拡大{index}")
    assert [turn[1] for turn in app._local_turns._turns] == ["拡大2", "拡大3"]

    app = _app(monkeypatch, FakeRouter(RouteDecision("map_zoom", {"direction": "in"})), registry, history_limit=0)
    app._voice_turn.handle_text("拡大")
    app._fast_router.decision = RouteDecision(None)
    app._voice_turn.handle_text("質問")
    assert app._agent.asked == ["質問"]


def test_failures_fall_back_to_agent_unchanged(monkeypatch):
    """振り分けできない・確認が必要・定義が消えた・実行に失敗したときは、元の発話をそのまま渡す。"""
    cases = [
        (FakeRouter(RouteDecision(None, reason="timeout")), FakeRegistry()),
        (FakeRouter(RouteDecision("map_navigate", {"destination": "博多"}), safety="confirm"), FakeRegistry()),
        (FakeRouter(RouteDecision("my_tool", {}), safety="agent"), FakeRegistry()),
        (FakeRouter(RouteDecision("gone", {}), missing=True), FakeRegistry()),
        (FakeRouter(RouteDecision("map_zoom", {"direction": "in"})), FakeRegistry(error=ToolError("引数"))),
        (FakeRouter(RouteDecision("map_zoom", {"direction": "in"})),
         FakeRegistry(ToolResult("map_zoom", False, "", 1, stderr="adb error"))),
    ]
    for router, registry in cases:
        app = _app(monkeypatch, router, registry)
        app._voice_turn.handle_text("地図拡大して")
        assert app._agent.asked == ["地図拡大して"]
        # ダッシュボードの発話は1回だけ（振り分けの分と二重にしない）。
        assert _messages(app, "user") == ["地図拡大して"]


def test_shadow_mode_only_logs(monkeypatch, caplog):
    """様子見モードでは判断を別スレッドで記録するだけで、必ずエージェントへ渡す。"""
    router = FakeRouter(RouteDecision("map_zoom", {"direction": "in"}, 50.0, "tool"))
    registry = FakeRegistry(ToolResult("map_zoom", True, "x", 0))
    app = _app(monkeypatch, router, registry, mode="shadow")
    with caplog.at_level("INFO", logger="argos.core.fast_route"):
        app._voice_turn.handle_text("地図拡大して")
        assert router.done.wait(2)
        for thread in threading.enumerate():
            if thread.name == "router-shadow":
                thread.join(2)
    assert app._agent.asked == ["地図拡大して"]
    assert registry.ran == []
    assert any("振り分け（様子見）" in record.message and "map_zoom" in record.message for record in caplog.records)


def test_shadow_log_without_router_is_noop(monkeypatch):
    """振り分けが無ければ何もしない。"""
    app = _app(monkeypatch, None)
    app._fast_route.log_shadow_route("x")
    assert app._fast_route.route("x", 0, None) is False


def test_relative_time_and_format():
    """何分前・何時間前・何日前を短く書き、会話履歴の行を作る。"""
    now = datetime.datetime(2026, 11, 22, 10, 0)
    assert relative_time(now - datetime.timedelta(seconds=30), now) == "1分以内"
    assert relative_time(now - datetime.timedelta(minutes=5), now) == "5分前"
    assert relative_time(now - datetime.timedelta(hours=3), now) == "3時間前"
    assert relative_time(now - datetime.timedelta(days=3), now) == "3日前"
    text = format_local_turns([(datetime.datetime(2026, 11, 22, 9, 41), "地図拡大して", "拡大したよ。")], now)
    assert text == "（前の会話：\n- 11月22日 9:41（19分前） 利用者「地図拡大して」 ARGOS「拡大したよ。」\n）\n"


def test_router_disabled_in_dry_run_and_created_when_enabled(monkeypatch):
    """dry_run や無効なら振り分けを作らず、有効なら作って、起動時に索引作りを始める。"""
    _patch_app(monkeypatch)
    refreshed = []
    monkeypatch.setattr("argos.core.app_components.ToolIndex.refresh", lambda _index, tools: refreshed.append(tools))
    assert ArgosApp(_settings())._fast_router is None
    assert ArgosApp(dataclasses.replace(_settings(), router_enabled=True, dry_run=True))._fast_router is None
    assert refreshed == []
    settings = dataclasses.replace(_settings(), router_enabled=True, dry_run=False, router_tool_dirs=("/tmp/none",))
    app = ArgosApp(settings)
    assert app._fast_router is not None
    assert app._tool_registry.tools() == {}
    assert refreshed == [{}]
    overridden = ArgosApp(dataclasses.replace(settings, extensions_overrides=("map_zoom",)))
    assert overridden._tool_registry._overrides == frozenset({"map_zoom"})


def test_load_router_settings(monkeypatch):
    """router.* の設定を読み、不正なモードはエラーにする。"""
    for name in ("ARGOS_ROUTER_ENABLED", "ARGOS_ROUTER_MODE", "ARGOS_ROUTER_URL", "ARGOS_ROUTER_MODEL",
                 "ARGOS_ROUTER_EMBEDDING_MODEL", "ARGOS_ROUTER_CANDIDATE_LIMIT",
                 "ARGOS_ROUTER_TIMEOUT_SECONDS", "ARGOS_ROUTER_TOOL_DIRS", "ARGOS_ROUTER_HISTORY_LIMIT",
                 "ARGOS_EXTENSIONS_OVERRIDES"):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert (settings.router_enabled, settings.router_mode, settings.router_model) == (False, "shadow", "gemma4:e4b")
    assert (settings.router.embedding_model, settings.router.candidate_limit) == ("embeddinggemma", 5)
    assert settings.router_timeout_seconds == 1.5
    assert settings.router_tool_dirs == () and settings.router_history_limit == 5
    assert settings.extensions.overrides == ()

    monkeypatch.setenv("ARGOS_ROUTER_ENABLED", "true")
    monkeypatch.setenv("ARGOS_ROUTER_MODE", "Active")
    monkeypatch.setenv("ARGOS_ROUTER_URL", "http://ollama-host:11434")
    monkeypatch.setenv("ARGOS_ROUTER_EMBEDDING_MODEL", "other-embed")
    monkeypatch.setenv("ARGOS_ROUTER_CANDIDATE_LIMIT", "0")
    monkeypatch.setenv("ARGOS_ROUTER_TIMEOUT_SECONDS", "99")
    monkeypatch.setenv("ARGOS_ROUTER_TOOL_DIRS", "~/a; /b")
    monkeypatch.setenv("ARGOS_ROUTER_HISTORY_LIMIT", "100")
    monkeypatch.setenv("ARGOS_EXTENSIONS_OVERRIDES", "map_zoom;car_navigate")
    settings = load_settings()
    assert settings.extensions.overrides == ("map_zoom", "car_navigate")
    assert settings.router_enabled and settings.router_mode == "active"
    assert settings.router_url == "http://ollama-host:11434"
    assert settings.router_timeout_seconds == 5.0
    assert (settings.router_embedding_model, settings.router_candidate_limit) == ("other-embed", 1)
    assert settings.router_tool_dirs == ("~/a", "/b")
    assert settings.router_history_limit == 20

    monkeypatch.setenv("ARGOS_ROUTER_MODE", "maybe")
    try:
        load_settings()
    except ValueError as exc:
        assert "router.mode" in str(exc)
    else:
        raise AssertionError("不正なモードはエラーにする")
