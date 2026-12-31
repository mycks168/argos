"""チャットとの接続が戻らないことを、本体の画面に知らせる。"""

from __future__ import annotations

import asyncio
import logging

from chat_bridge.argos_client import ArgosClient, ArgosError, Notice

log = logging.getLogger(__name__)

ALERT_AFTER_SECONDS = 5 * 60.0


class ConnectionWatch:
    """1つのボットの接続を見張る。"""

    def __init__(self, bot_name: str, argos: ArgosClient) -> None:
        """ボットの名前と、知らせる先を受け取る。"""
        self._bot_name = bot_name
        self._argos = argos
        self._alert: asyncio.Task[None] | None = None

    def disconnected(self) -> None:
        """切れたら時間を計り始める。つなぎ直しに失敗するたびに呼ばれるので、計っている間は続ける。"""
        if self._alert is None:
            self._alert = asyncio.create_task(self._alert_later())

    def connected(self) -> None:
        """戻ったら計るのをやめる。"""
        if self._alert is not None:
            self._alert.cancel()
            self._alert = None

    async def _alert_later(self) -> None:
        """決めた時間が過ぎたら、画面に出す。"""
        await asyncio.sleep(ALERT_AFTER_SECONDS)
        text = f"ボット「{self._bot_name}」が、5分以上チャットにつながっていません。家族の投稿は届きません。"
        try:
            await self._argos.notify(Notice("チャットとの接続", text, is_spoken=False))
        except ArgosError as failure:
            log.warning("接続が切れていることを知らせられませんでした: %s", failure)
