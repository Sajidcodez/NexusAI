"""Bound request bodies and prevent caching of local API responses."""

import json

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_JSON_BYTES = 32 * 1024
_JSON_POSTS = {"/v1/search", "/v1/answers", "/v1/session/login"}


def error_response(status: int, code: str) -> JSONResponse:
    return JSONResponse({"detail": {"code": code}}, status_code=status)


def _unique_keys(pairs: list[tuple]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON member")
        value[key] = item
    return value


def _invalid_constant(_value: str) -> None:
    raise ValueError("JSON numbers must be finite")


class RequestBoundary:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_uncached(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        if scope["method"] != "POST" or scope["path"] not in _JSON_POSTS:
            await self.app(scope, receive, send_uncached)
            return

        headers = Headers(scope=scope)
        content_types = headers.getlist("content-type")
        if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
            await error_response(415, "expected_json")(scope, receive, send_uncached)
            return
        lengths = headers.getlist("content-length")
        if lengths:
            length = lengths[0]
            if len(lengths) != 1 or not length.isascii() or not length.isdecimal() or len(length) > 20:
                await error_response(400, "invalid_content_length")(scope, receive, send_uncached)
                return
            if int(length) > MAX_JSON_BYTES:
                await error_response(413, "payload_too_large")(scope, receive, send_uncached)
                return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_JSON_BYTES:
                await error_response(413, "payload_too_large")(scope, receive, send_uncached)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        if lengths and len(body) != int(lengths[0]):
            await error_response(400, "invalid_content_length")(scope, receive, send_uncached)
            return
        try:
            json.loads(body.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            await error_response(422, "invalid_request")(scope, receive, send_uncached)
            return

        consumed = False

        async def replay() -> Message:
            nonlocal consumed
            if not consumed:
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send_uncached)
