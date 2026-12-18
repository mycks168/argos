"""Agent Runner の起動処理のテスト。"""

from types import SimpleNamespace

import argos.agent_runner_main as runner_main


def test_main_starts_runner_with_runner_settings(monkeypatch, tmp_path):
    """Runner の設定から状態置き場・トークン・待ち受け先を決めて起動する。"""
    calls = []
    settings = SimpleNamespace(
        agent_runner=SimpleNamespace(state_dir=str(tmp_path), token="secret", host="127.0.0.1", port=28765)
    )

    class FakeStore:
        """状態置き場の作成を記録する。"""

        def __init__(self, path):
            calls.append(("store", path))

    class FakeRunner:
        """Runner の作成と開始処理を記録する。"""

        def __init__(self, given_settings, store):
            calls.append(("runner", given_settings is settings, isinstance(store, FakeStore)))

        def start_job_pruning(self):
            calls.append(("pruning",))

        def start_reply_collection(self):
            calls.append(("collection",))

    class FakeServer:
        """HTTP サーバーの作成と待ち受けを記録する。"""

        def __init__(self, runner, token):
            calls.append(("server", token))

        def serve_forever(self, host, port):
            calls.append(("serve", host, port))

    monkeypatch.setattr(runner_main, "load_settings", lambda: settings)
    monkeypatch.setattr(runner_main, "AgentJobStore", FakeStore)
    monkeypatch.setattr(runner_main, "AgentRunner", FakeRunner)
    monkeypatch.setattr(runner_main, "AgentRunnerServer", FakeServer)

    runner_main.main()

    assert calls == [
        ("store", tmp_path),
        ("runner", True, True),
        ("pruning",),
        ("collection",),
        ("server", "secret"),
        ("serve", "127.0.0.1", 28765),
    ]
