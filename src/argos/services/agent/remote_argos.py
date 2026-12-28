"""別のArgosを会話スロットとして利用するクライアント。"""

from __future__ import annotations

import json
from collections.abc import Iterable
from urllib.parse import urlencode

import requests

from argos.config.agent_slot import AgentSlot
from argos.config.settings import Settings


class RemoteArgosClient:
    """リモートArgosのTerminal APIへテキストターンを転送する。"""

    def __init__(self, settings: Settings, slot: AgentSlot) -> None:
        """表示スロットに対応する接続設定を保持する。"""
        self._slot = slot
        self._settings = settings
        if slot.slot_type != "remote" or not slot.remote_url:
            raise ValueError(f"リモートArgos設定が見つかりません: {slot.name}")

    @property
    def current_name(self) -> str:
        """ローカル側の表示スロット名を返す。"""
        return self._slot.name

    @property
    def current_provider(self) -> str:
        """仮想provider名を返す。"""
        return self._slot.provider

    @property
    def current_model(self) -> str:
        """表示用モデル名を返す。"""
        return self._slot.model or f"{self._slot.remote_provider}@remote"

    def next_slot(self) -> str:
        """単一スロットなので同じ名前を返す。"""
        return self.current_name

    def select_slot(self, name: str, provider: str) -> str:
        """単一スロットが一致する場合だけ選択する。"""
        if name != self.current_name or provider != self.current_provider:
            raise ValueError(f"エージェントスロットが見つかりません: {name} ({provider})")
        return self.current_name

    def reset_current(self) -> None:
        """リモートスロットを選択してセッションリセットを依頼する。"""
        self._select_remote_slot()
        response = requests.post(
            f"{self._slot.remote_url}/api/control",
            headers=self._headers(json_content=True),
            json={"action": "reset_agent_session"},
            timeout=10,
        )
        response.raise_for_status()

    def ask(self, prompt: str) -> str:
        """リモートArgosへ送り、最終応答を返す。"""
        return "".join(self.ask_stream(prompt))

    def ask_stream(self, prompt: str) -> Iterable[str]:
        """リモートArgosのSSEからテキスト差分を返す。"""
        yield from self._turn_stream(prompt, False)

    def observe_stream(self) -> Iterable[str]:
        """新しい発言を送らず、接続先の端末入力の回答を中継する。"""
        yield from self._turn_stream("端末から入力", True)

    def background_stream(self, event_id: str) -> Iterable[str]:
        """リモートの子回答を通常入力として再送しない。"""
        yield from self._turn_stream(event_id, True, is_background=True)

    def _turn_stream(self, prompt: str, is_observing: bool, is_background: bool = False) -> Iterable[str]:
        """端末入力の回収でも既存の認証・SSE処理を共用する。"""
        if not is_background:
            self._select_remote_slot()
        # スロットを指定し、接続先の高速振り分けではなく、選んだエージェントに答えさせる。
        query = {"name": self._slot.remote_name, "provider": self._slot.remote_provider}
        if is_observing:
            query["input_mode"] = "background" if is_background else "observe"
        response = requests.post(
            f"{self._slot.remote_url}/api/terminal/turn?{urlencode(query)}",
            headers=self._headers(text_content=True),
            data=prompt.encode("utf-8"),
            stream=True,
            timeout=_stream_timeout(self._settings.remote_argos_timeout_seconds),
        )
        response.raise_for_status()
        # requestsはcharset未指定のtext/*をISO-8859-1とみなすため、SSEはUTF-8へ固定する。
        response.encoding = "utf-8"
        try:
            yield from self._response_deltas(response, should_require_done=is_background)
        finally:
            response.close()

    @staticmethod
    def _response_deltas(response: requests.Response, should_require_done: bool) -> Iterable[str]:
        """子の通知は途中切断を成功にせず、既存の通常応答とは互換に読む。"""
        did_complete = False
        for raw_line in response.iter_lines(decode_unicode=True):
            line = raw_line if isinstance(raw_line, str) else raw_line.decode("utf-8")
            if not line.startswith("data: "):
                continue
            payload = json.loads(line[6:])
            event = str(payload.get("event", ""))
            if event == "text" and payload.get("delta"):
                yield str(payload["delta"])
            elif event == "error":
                raise RuntimeError(str(payload.get("message", "リモートArgosでエラーが発生しました")))
            did_complete = did_complete or event == "done"
        if should_require_done and not did_complete:
            raise RuntimeError("リモートの子回答が完了前に切断されました")

    def load_current_history(self) -> list[dict[str, object]]:
        """リモート側の対象スロットから会話履歴を取得する。"""
        query = urlencode({"name": self._slot.remote_name, "provider": self._slot.remote_provider})
        response = requests.get(
            f"{self._slot.remote_url}/api/terminal/history?{query}",
            headers=self._headers(),
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
        messages = payload.get("messages", [])
        return [item for item in messages if isinstance(item, dict)] if isinstance(messages, list) else []

    def _select_remote_slot(self) -> None:
        """リモートArgosで対象スロットを選択する。"""
        response = requests.post(
            f"{self._slot.remote_url}/api/terminal/slots/select",
            headers=self._headers(json_content=True),
            json={
                "name": self._slot.remote_name,
                "provider": self._slot.remote_provider,
            },
            timeout=10,
        )
        response.raise_for_status()

    def _headers(self, *, json_content: bool = False, text_content: bool = False) -> dict[str, str]:
        """認証とコンテンツ種別を含むHTTPヘッダーを返す。"""
        headers = {"Accept": "text/event-stream"}
        if self._slot.remote_token:
            headers["Authorization"] = f"Bearer {self._slot.remote_token}"
        if json_content:
            headers["Content-Type"] = "application/json"
        if text_content:
            headers["Content-Type"] = "text/plain; charset=utf-8"
        return headers


def _stream_timeout(timeout_seconds: float) -> tuple[float, float | None]:
    """接続は5秒で打ち切り、0以下の応答待ちは無制限として返す。"""
    read_timeout = timeout_seconds if timeout_seconds > 0 else None
    return (5.0, read_timeout)
