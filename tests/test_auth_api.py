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
    cfg = Settings(TOKEN, admin_ids=frozenset({99}))
    dispatcher = Dispatcher()
    products = MockProductRepository()
    service = OrderService(redis, products, ManualPaymentProvider())
    dispatcher.include_router(build_router(cfg, service))
    async def send(text, uid, seq):
        update = Update(update_id=seq, message=Message(
            message_id=seq, date=int(time.time()), chat=Chat(id=uid, type="private"),
            from_user=User(id=uid, is_bot=False, first_name="Demo"), text=text))
        await dispatcher.feed_update(bot, update)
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
