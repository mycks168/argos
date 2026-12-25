"""スロットごとの会話の履歴。今のスロット・メッセージの所属・設定から外したスロットの履歴を持つ。

`DashboardState` のロックの中だけで使う。自分ではロックを持たない。
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from copy import deepcopy

from argos.services.dashboard.dashboard_conversions import message_from_history
from argos.services.dashboard.dashboard_models import Message
from argos.services.dashboard.dashboard_time import now_iso


def slot_key(name: str, provider: str) -> str:
    """会話の履歴をスロットごとに分けるためのキーを作る。"""
    return f"{provider}\0{name}"


# スロットを選ぶ前に届いた会話の置き場所
UNSELECTED_SLOT_KEY = slot_key("", "")


class ConversationLog:
    """スロットごとに上限まで持つ会話と、メッセージがどのスロットのものか。"""

    def __init__(self, max_messages: int) -> None:
        """スロットごとに持つ件数の上限を受け取る。"""
        self._max_messages = max_messages
        self.current_key = UNSELECTED_SLOT_KEY
        self._by_slot: dict[str, deque[Message]] = {UNSELECTED_SLOT_KEY: self._new_log()}
        self._slot_of_message: dict[str, str] = {}
        # 設定から外したスロットの保存済み履歴。画面には出さず、保存時に書き戻して失わないようにする
        self._hidden: dict[str, list[Mapping[str, object]]] = {}

    def select(self, key: str) -> None:
        """今のスロットを切り替える。"""
        self.current_key = key
        self._by_slot.setdefault(key, self._new_log())

    def current_messages(self) -> list[Message]:
        """今のスロットの会話の写しを返す。"""
        return self.messages(self.current_key)

    def messages(self, key: str) -> list[Message]:
        """指定したスロットの会話の写しを返す。"""
        return deepcopy(list(self._by_slot.get(key, ())))

    def add(self, key: str, role: str, text: str, *, streaming: bool) -> str:
        """指定したスロットにメッセージを足し、その ID を返す。"""
        message_id = uuid.uuid4().hex
        self._by_slot.setdefault(key, self._new_log()).append(
            {"id": message_id, "role": role, "text": text, "streaming": streaming, "created_at": now_iso()}
        )
        self._slot_of_message[message_id] = key
        self._forget_dropped_messages()
        return message_id

    def replace(self, key: str, messages: Sequence[Mapping[str, object]]) -> None:
        """指定したスロットの会話を、外から届いた履歴の新しい分で置き換える。形の合わないものは捨てる。"""
        normalized = self._new_log()
        for item in messages[-self._max_messages :]:
            message = message_from_history(item, uuid.uuid4().hex, now_iso())
            if message is None:
                continue
            normalized.append(message)
            self._slot_of_message[message["id"]] = key
        self._by_slot[key] = normalized
        self._forget_dropped_messages()

    def find(self, message_id: str) -> Message | None:
        """ID のメッセージを返す。書き換えると履歴にも反映される。"""
        messages = self._by_slot.get(self._slot_of_message.get(message_id, self.current_key), ())
        return next((message for message in messages if message["id"] == message_id), None)

    def last_assistant_message(self, key: str) -> Message | None:
        """指定したスロットで、中身のある最後のエージェントの返事を返す。書き換えると履歴にも反映される。"""
        messages = self._by_slot.get(key, ())
        return next(
            (message for message in reversed(messages) if message.get("role") == "assistant" and message.get("text")),
            None,
        )

    def hide(self, key: str, messages: Sequence[Mapping[str, object]]) -> None:
        """設定にないスロットの保存済み履歴を、画面に出さずに持っておく。"""
        self._hidden[key] = deepcopy(list(messages))

    def export(self) -> dict[str, list[Mapping[str, object]]]:
        """保存するため、スロットを選ぶ前の分を除いた全スロットの履歴を返す。"""
        histories: dict[str, list[Mapping[str, object]]] = deepcopy(self._hidden)
        histories.update(
            {key: deepcopy(list(messages)) for key, messages in self._by_slot.items() if key != UNSELECTED_SLOT_KEY}
        )
        return histories

    def _new_log(self) -> deque[Message]:
        """上限付きの空の履歴を作る。"""
        return deque(maxlen=self._max_messages)

    def _forget_dropped_messages(self) -> None:
        """上限を超えて消えたメッセージの所属を忘れる。"""
        existing_ids = {message["id"] for messages in self._by_slot.values() for message in messages}
        for message_id in list(self._slot_of_message):
            if message_id not in existing_ids:
                del self._slot_of_message[message_id]
