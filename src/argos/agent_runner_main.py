"""Agent Runner のエントリーポイント。"""

from __future__ import annotations

import logging
from pathlib import Path

from argos.config.loading import load_settings
from argos.services.agent.runner.job_store import AgentJobStore
from argos.services.agent.runner.agent_runner import AgentRunner
from argos.services.agent.runner.server import AgentRunnerServer


def main() -> None:
    """設定を読み込み、Agent Runner HTTPサーバーを起動する。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    store = AgentJobStore(Path(settings.agent_runner.state_dir))
    runner = AgentRunner(settings, store)
    # 届け終わった古いジョブの記録を、起動時と1時間ごとに消す。
    runner.start_job_pruning()
    runner.start_reply_collection()
    server = AgentRunnerServer(runner, token=settings.agent_runner.token)
    server.serve_forever(settings.agent_runner.host, settings.agent_runner.port)


if __name__ == "__main__":
    main()
