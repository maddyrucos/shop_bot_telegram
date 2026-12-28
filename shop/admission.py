"""Bound the unauthenticated and chunked API surface before JSON parsing."""
import asyncio

from starlette.responses import JSONResponse

from .auth import InitDataError, verify_init_data
from .config import Settings

MAX_BODY_BYTES = 16 * 1024
BODY_TIMEOUT_SECONDS = 10
AUTH_REQUIRED = "Откройте магазин из Telegram повторно"


class APIAdmission:
    """Authenticate headers first, then read at most MAX_BODY_BYTES.

    ASGI is used rather than FastAPI dependencies because FastAPI parses request
    bodies before resolving those dependencies. A buffered, bounded request is
    passed to the application only after authentication and complete admission.
    """

    def __init__(self, app, *, config: Settings):
        self.app = app
        self.config = config

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        api = path == "/api" or path.startswith("/api/")

        async def secured_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend([
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    # Telegram clients can embed Mini Apps. Do not send a
                    # frame-ancestors restriction which would break Telegram Web.
                    (b"content-security-policy", (b"default-src 'self'; "
                     b"script-src 'self' https://telegram.org; "
                     b"style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                     b"connect-src 'self'; object-src 'none'; base-uri 'none'; "
                     b"form-action 'none'")),
                ])
                if api or path in ("/", "/healthz"):
                    headers = [(key, value) for key, value in headers if key != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        async def reject(status: int, detail: str):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, secured_send)

        if not api:
            await self.app(scope, receive, secured_send)
            return

        headers = scope.get("headers", [])
        raw = [v for k, v in headers if k.lower() == b"x-telegram-init-data"]
        try:
            if len(raw) != 1 or len(raw[0]) > 16384:
                raise InitDataError(AUTH_REQUIRED)
            uid = verify_init_data(raw[0].decode("ascii"), self.config.bot_token,
                                   self.config.auth_ttl_seconds)
        except (InitDataError, UnicodeError):
            await reject(401, AUTH_REQUIRED)
            return
        if not self.config.allows(uid):
            await reject(403, "Тестовый магазин доступен только участникам пилота")
            return

        lengths = [v for k, v in headers if k.lower() == b"content-length"]
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 10:
                await reject(400, "Некорректное тело запроса")
                return
            if int(lengths[0]) > MAX_BODY_BYTES:
                await reject(413, "Слишком большой запрос")
                return
        encodings = [v.lower() for k, v in headers if k.lower() == b"content-encoding"]
        if encodings and encodings != [b"identity"]:
            await reject(415, "Сжатое тело запроса не поддерживается")
            return
        if scope["method"] == "POST":
            types = [v.lower().split(b";", 1)[0].strip()
                     for k, v in headers if k.lower() == b"content-type"]
            if types != [b"application/json"]:
                await reject(415, "Требуется application/json")
                return
        body = bytearray()
        try:
            async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(chunk) > MAX_BODY_BYTES - len(body):
                        await reject(413, "Слишком большой запрос")
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await reject(408, "Истекло время приёма запроса")
            return

        if lengths and len(body) != int(lengths[0]):
            await reject(400, "Некорректное тело запроса")
            return
        if scope["method"] != "POST" and body:
            await reject(400, "Некорректное тело запроса")
            return
        scope.setdefault("state", {})["telegram_user_id"] = uid
        consumed = False

        async def bounded_receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, secured_send)
