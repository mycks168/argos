"""スキルから送信の依頼を受ける HTTP の窓口。"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Annotated

from aiohttp import web
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from chat_bridge.port import ChatError, ChatTimeoutError
from chat_bridge.sender import MessageSender, UnknownDestinationError

log = logging.getLogger(__name__)

HEALTH_PATH = "/healthz"
MAX_TEXT_LENGTH = 2000
MAX_BODY_BYTES = 64 * 1024
SENDER_KEY = web.AppKey("sender", MessageSender)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class MessageRequest(BaseModel):
    """送信の依頼。"""

    model_config = ConfigDict(extra="forbid")

    destination: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT_LENGTH)]


def build_app(sender: MessageSender, api_token: str) -> web.Application:
    """窓口を組み立てる。稼働の確認のほかは、Bearer のトークンを求める。"""

    @web.middleware
    async def require_token(request: web.Request, handler: Handler) -> web.StreamResponse:
        """トークンが合わない要求を断る。"""
        given = request.headers.get("Authorization", "").encode()
        if request.path != HEALTH_PATH and not hmac.compare_digest(given, f"Bearer {api_token}".encode()):
            return _error(HTTPStatus.UNAUTHORIZED, "認証に失敗しました")
        return await handler(request)

    app = web.Application(middlewares=[require_token], client_max_size=MAX_BODY_BYTES)
    app[SENDER_KEY] = sender
    app.router.add_get(HEALTH_PATH, _health)
    app.router.add_get("/v1/destinations", _list_destinations)
    app.router.add_post("/v1/messages", _send_message)
    return app


async def _health(_request: web.Request) -> web.Response:
    """動いていることを返す。"""
    return web.json_response({"status": "ok"})


async def _list_destinations(request: web.Request) -> web.Response:
    """選べる宛先の名前と呼び方を返す。"""
    return web.json_response({"destinations": request.app[SENDER_KEY].destination_names()})


async def _send_message(request: web.Request) -> web.Response:
    """宛先へ投稿し、送った宛先の名前と投稿の番号を返す。"""
    try:
        message = MessageRequest.model_validate_json(await request.read())
    except ValidationError as failure:
        fields = ", ".join(sorted({str(error["loc"][0]) if error["loc"] else "本文" for error in failure.errors()}))
        return _error(HTTPStatus.BAD_REQUEST, f"入力が不正です: {fields}")
    try:
        sent = await request.app[SENDER_KEY].send(message.destination, message.text)
    except UnknownDestinationError as failure:
        return _error(HTTPStatus.NOT_FOUND, str(failure))
    except ChatError as failure:
        log.warning("投稿に失敗しました: 宛先=%s: %s", message.destination, failure, exc_info=failure.__cause__)
        is_unknown = isinstance(failure, ChatTimeoutError)
        return _error(HTTPStatus.GATEWAY_TIMEOUT if is_unknown else HTTPStatus.BAD_GATEWAY, str(failure))
    log.info("投稿しました: 宛先=%s 番号=%s", sent.destination, sent.message_id)
    return web.json_response({"destination": sent.destination, "message_id": sent.message_id})


def _error(status: HTTPStatus, message: str) -> web.Response:
    """理由を付けて失敗を返す。"""
    return web.json_response({"error": message}, status=status)
