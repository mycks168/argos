"""右の通知の一覧と、画面中央の大きな知らせ（center_alert）。

`DashboardState` のロックの中だけで使う。自分ではロックを持たない。
"""

from __future__ import annotations

import uuid
from collections import deque
from copy import deepcopy

from argos.services.dashboard.dashboard_models import (
    CenterAlert,
    Notification,
    NotificationLook,
    NotificationSpeech,
)
from argos.services.dashboard.dashboard_time import now_iso

ERROR_PRIORITY = "high"


class NotificationBoard:
    """新しい順に上限まで持つ通知と、中央の知らせ。"""

    def __init__(self, max_notifications: int) -> None:
        """持つ件数の上限を受け取る。"""
        self._notifications: deque[Notification] = deque(maxlen=max_notifications)
        self.center_alert: CenterAlert = {"active": False, "updated_at": now_iso()}

    def items(self) -> list[Notification]:
        """通知の写しを、古い順に返す。"""
        return deepcopy(list(self._notifications))

    def add(self, title: str, text: str, source: str, look: NotificationLook, speech: NotificationSpeech) -> Notification:
        """通知を足して返す。中央に出す通知なら、中央の知らせも差し替える。"""
        notice: Notification = {
            "id": uuid.uuid4().hex,
            "title": title,
            "text": text,
            "source": source,
            "priority": look.priority,
            "image_url": look.image_url,
            "link_url": look.link_url,
            "display": look.display,
            "duration_seconds": look.duration_seconds,
            "created_at": now_iso(),
        }
        if speech.title:
            notice["speech_title"] = speech.title
        if speech.text:
            notice["speech_text"] = speech.text
        if speech.sender_speaks:
            notice["sender_speaks"] = True
        self._notifications.append(notice)
        if look.display == "center":
            self.center_alert = {"active": True, **notice, "updated_at": now_iso()}
        return notice.copy()

    def latest_error(self, source: str, text: str) -> Notification | None:
        """直前の通知が同じ内容のエラーなら、それを返す。同じエラーを何度も積まないために使う。"""
        if not self._notifications:
            return None
        latest = self._notifications[-1]
        is_same = latest["title"] == _error_title(source) and latest["text"] == text
        return latest.copy() if is_same and latest["priority"] == ERROR_PRIORITY else None

    def add_error(self, source: str, text: str) -> Notification:
        """内部のエラーを、優先度の高いトーストとして足して返す。"""
        look = NotificationLook(priority=ERROR_PRIORITY, display="toast", duration_seconds=0.0)
        return self.add(_error_title(source), text, source, look, NotificationSpeech())

    def clear(self) -> None:
        """通知をすべて消す。"""
        self._notifications.clear()

    def clear_center_alert(self) -> None:
        """中央の知らせを消す。"""
        self.center_alert = {"active": False, "updated_at": now_iso()}


def _error_title(source: str) -> str:
    """エラーの通知の題名を返す。"""
    return f"{source} エラー"
