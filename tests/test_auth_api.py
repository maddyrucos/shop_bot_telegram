import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import fakeredis.aioredis
import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import Chat, Message, Update, User

from shop.api import create_app
from shop.auth import InitDataError, verify_init_data
from shop.bot import build_router
from shop.catalog import MockProductRepository
from shop.config import Settings
from shop.orders import OrderService
from shop.payments import ManualPaymentProvider

TOKEN = "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def signed(uid=1, stamp=None, **extra):
    fields = {"user": json.dumps({"id": uid, "first_name": "Test"}),
              "auth_date": str(int(time.time()) if stamp is None else stamp), **extra}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    return urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


def test_init_data_signature_ttl_and_duplicate_fields():
    now = int(time.time())
    assert verify_init_data(signed(123, now), TOKEN, 3600, now=now) == 123
    for raw in [signed(123, now - 3601), signed(123, now + 31), signed(True, now),
                signed(123, now) + "&user=%7B%7D", signed(123, now).replace("Test", "Other"),
                signed(123, now).replace("hash=", "hash=0"), ""]:
        with pytest.raises(InitDataError):
            verify_init_data(raw, TOKEN, 3600, now=now)


async def test_api_checkout_isolation_admin_and_retry():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(Settings(TOKEN, admin_ids=frozenset({99})), redis=redis)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://test") as client):
        def headers(uid):
            return {"X-Telegram-Init-Data": signed(uid)}
        assert (await client.get("/api/products")).status_code == 401
        catalog = await client.get("/api/products", headers=headers(7))
        assert catalog.status_code == 200
        product = catalog.json()["products"][0]
        payload = {"items": [{"product_id": product["id"], "quantity": 2}],
                   "idempotency_key": "test-key-001"}
        response = await client.post("/api/orders", json=payload, headers=headers(7))
        assert response.status_code == 201, response.text
        order = response.json()
        assert order["total_minor"] == 2 * product["price_minor"]
        assert order["status"] == "pending"
        assert "user_id" not in order and "decided_by" not in order
        replay = await client.post("/api/orders", json=payload, headers=headers(7))
        assert replay.json()["id"] == order["id"]
        path = "/api/orders/" + order["id"]
        assert (await client.get(path, headers=headers(8))).status_code == 404
        assert (await client.get("/api/orders", headers=headers(8))).json() == {"orders": []}
        admin = "/api/admin/orders/" + order["id"] + "/decision"
        pending = "/api/admin/orders/pending"
        assert (await client.get(pending, headers=headers(7))).status_code == 403
        assert [o["id"] for o in (await client.get(pending, headers=headers(99))).json()["orders"]] == [order["id"]]
        assert (await client.post(admin, json={"decision":"confirmed"},
                                  headers=headers(7))).status_code == 403
        approved = await client.post(admin, json={"decision":"confirmed"}, headers=headers(99))
        assert approved.status_code == 200
        assert (await client.get(pending, headers=headers(99))).json() == {"orders": []}
        assert (await client.get(path, headers=headers(7))).json()["status"] == "confirmed"
        assert (await client.post(admin, json={"decision":"rejected"},
                                  headers=headers(99))).status_code == 409
        assert (await client.get(path, headers=headers(7))).headers["cache-control"] == "no-store"
    await redis.aclose()


class Recorder(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
    async def close(self):
        pass
    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        return True
    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):
        if False:
            yield b""


async def test_bot_start_and_admin_commands_through_dispatcher():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    session = Recorder()
    bot = Bot(TOKEN, session=session)
    cfg = Settings(TOKEN, admin_ids=frozenset({99}), pilot_user_ids=frozenset({7}))
    dispatcher = Dispatcher()
    products = MockProductRepository()
    service = OrderService(redis, products, ManualPaymentProvider())
    dispatcher.include_router(build_router(cfg, service))
    async def send(text, uid, seq):
        update = Update(update_id=seq, message=Message(
            message_id=seq, date=int(time.time()), chat=Chat(id=uid, type="private"),
            from_user=User(id=uid, is_bot=False, first_name="Demo"), text=text))
        await dispatcher.feed_update(bot, update)
    for command in ("/start", "/admin", "/pending", "/confirm no-order", "/reject no-order"):
        await send(command, 8, 100 + len(command))
    assert session.calls == []
    await send("/start", 7, 1)
    assert session.calls[-1].reply_markup.inline_keyboard[0][0].web_app.url == cfg.webapp_url
    await send("/confirm no-order", 7, 2)
    assert session.calls[-1].text == "Нет доступа."
    await send("/admin", 99, 3)
    assert "/confirm" in session.calls[-1].text
    await send("/pending", 7, 4)
    assert session.calls[-1].text == "Нет доступа."
    await send("/pending", 99, 5)
    assert "Нет заказов" in session.calls[-1].text
    product = products.list()[0]
    order = await service.create(7, [{"product_id": product.id, "quantity": 1}], "bot-test-1")
    await send("/pending", 99, 6)
    assert order.id in session.calls[-2].text
    await send(f"/confirm {order.id}", 99, 7)
    assert (await service.get(7, order.id)).status.value == "confirmed"
    await send("/pending", 99, 8)
    assert "Нет заказов" in session.calls[-1].text
    await redis.aclose()


def test_reject_ambiguous_signed_fields_and_invalid_unicode():
    # A legitimate HMAC must not authorize ambiguous LF-separated fields,
    # including malformed field names; encoding errors are authentication failures.
    for raw in [signed(7, weird="x\nuser={}"), signed(7, **{"weird=x": "y"}),
                "\ud800", signed(7, stamp="+123")]:
        with pytest.raises(InitDataError):
            verify_init_data(raw, TOKEN, 3600)


async def test_authentication_precedes_body_read_and_rejects_duplicate_headers():
    from shop.admission import APIAdmission

    calls = []

    async def unreachable_app(scope, receive, send):
        pytest.fail("Unauthenticated body reached app")

    async def receive():
        pytest.fail("Unauthenticated body was read")

    async def send(message):
        calls.append(message)

    middleware = APIAdmission(unreachable_app, config=Settings(TOKEN))
    for headers in [[], [(b"x-telegram-init-data", signed(7).encode())] * 2]:
        calls.clear()
        await middleware({"type": "http", "path": "/api/orders", "method":"POST",
                          "headers": headers}, receive, send)
        assert calls[0]["status"] == 401
        assert (b"cache-control", b"no-store") in calls[0]["headers"]


async def test_body_bound_for_length_and_streaming_and_clean_validation():
    from shop.admission import MAX_BODY_BYTES

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(Settings(TOKEN), redis=redis)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://test") as client):
        h = {"X-Telegram-Init-Data": signed(7), "Content-Type": "application/json"}
        data = b"x" * (MAX_BODY_BYTES + 1)
        assert (await client.post("/api/orders", headers=h, content=data)).status_code == 413

        async def chunks():
            yield b"x" * MAX_BODY_BYTES
            yield b"y"

        streamed = await client.post("/api/orders", headers=h, content=chunks())
        assert streamed.status_code == 413
        assert streamed.headers["cache-control"] == "no-store"
        assert (await client.post("/api/orders", headers={**h, "Content-Encoding":"gzip"},
                                  content=b"bad")).status_code == 415
        assert (await client.post("/api/orders", headers={**h, "Content-Type":"text/plain"},
                                  content=b"{}")).status_code == 415
        invalid = await client.post("/api/orders", headers=h,
                                    content=b'{"sensitive":"secret-canary"}')
        assert invalid.status_code == 422 and "secret-canary" not in invalid.text
        assert "https://telegram.org" in invalid.headers["content-security-policy"]
        assert (await client.get("/api/orders", headers=h)).json() == {"orders": []}
    await redis.aclose()


async def test_pilot_allowlist_and_order_quota_and_readiness(monkeypatch):
    cfg = Settings(TOKEN, pilot_user_ids=frozenset({7}), admin_ids=frozenset({99}),
                   max_orders_per_user=1, max_pending_orders=1)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(cfg, redis=redis)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://test") as client):
        def headers(uid):
            return {"X-Telegram-Init-Data": signed(uid)}
        assert (await client.get("/api/products", headers=headers(8))).status_code == 403
        assert (await client.get("/api/products", headers=headers(99))).status_code == 200
        payload = {"items": [{"product_id": "starter-pack", "quantity": 1}],
                   "idempotency_key": "test-key"}
        first = await client.post("/api/orders", json=payload, headers=headers(7))
        assert first.status_code == 201
        assert (await client.post("/api/orders", json=payload, headers=headers(7))).json() == first.json()
        payload["idempotency_key"] = "new-key"
        assert (await client.post("/api/orders", json=payload, headers=headers(7))).status_code == 429
        assert (await client.get("/healthz")).status_code == 200

        async def refused(*args, **kwargs):
            from redis.exceptions import ResponseError
            raise ResponseError("DO NOT EXPOSE")

        monkeypatch.setattr(redis, "set", refused)
        health = await client.get("/healthz")
        assert health.status_code == 503 and "DO NOT EXPOSE" not in health.text
        assert health.headers["cache-control"] == "no-store"
        assert (await client.get("/dev-preview")).status_code == 404
    await redis.aclose()


def test_vps_settings_fail_closed():
    with pytest.raises(ValueError, match="PILOT_USER_IDS"):
        Settings(TOKEN, require_pilot=True)
    with pytest.raises(ValueError, match="named Redis user"):
        Settings(TOKEN, require_pilot=True, pilot_user_ids=frozenset({7}))
    cfg = Settings(TOKEN, require_pilot=True, pilot_user_ids=frozenset({7}),
                   redis_url="redis://shop:synthetic@redis:6379/0")
    assert cfg.allows(7) and not cfg.allows(8)
    with pytest.raises(ValueError):
        Settings("placeholder")


async def test_storage_startup_does_not_swallow_acl_errors(monkeypatch):
    from redis.exceptions import NoPermissionError

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(Settings(TOKEN), redis=redis)

    async def denied(*args, **kwargs):
        raise NoPermissionError("write denied")

    monkeypatch.setattr(redis, "set", denied)
    with pytest.raises(NoPermissionError):
        async with app.router.lifespan_context(app):
            pytest.fail("startup with denied ACL")
    await redis.aclose()
