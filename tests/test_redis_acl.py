"""Optional real Redis ACL, persistence and recovery test (isolated loopback instance).

Set REDIS_TEST_SERVER to an existing Redis 7.4+ executable. No externally exposed socket,
running Redis, external token, or pre-existing database is used.
"""
import asyncio
import os
import shutil
import socket
import subprocess
from pathlib import Path

import httpx
import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError
from test_auth_api import TOKEN, signed

from shop.api import create_app
from shop.catalog import MockProductRepository
from shop.config import Settings
from shop.orders import OrderService
from shop.payments import ManualPaymentProvider

SERVER = os.environ.get("REDIS_TEST_SERVER")
pytestmark = pytest.mark.skipif(not SERVER, reason="REDIS_TEST_SERVER not configured")
SHOP = "synthetic_redis_shop_test_only_1234567890"
OPERATOR = "synthetic_redis_operator_test_only_1234567890"


def spawn_redis(directory, acl):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (directory / "redis.log").open("ab") as log:
        proc = subprocess.Popen(
            [SERVER, "--bind", "127.0.0.1", "--port", str(port),
             "--dir", str(directory),
             "--aclfile", str(acl), "--appendonly", "yes", "--appendfsync", "everysec",
             "--maxmemory", "128mb", "--maxmemory-policy", "noeviction"],
            stdout=log, stderr=subprocess.STDOUT,
        )
    return proc, port


async def start_redis(directory, acl):
    proc, port = await asyncio.to_thread(spawn_redis, directory, acl)
    shop = Redis(host="127.0.0.1", port=port, username="shop", password=SHOP,
                 decode_responses=True, socket_connect_timeout=.2)
    operator = Redis(host="127.0.0.1", port=port, username="operator", password=OPERATOR,
                     decode_responses=True, socket_connect_timeout=.2)
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail("Disposable Redis exited at startup")
            try:
                if await shop.ping():
                    # Verify this process owns the selected port and we are
                    # connected to its instance before sending any writes.
                    if int((await operator.info("server"))["process_id"]) != proc.pid:
                        pytest.fail("Unexpected Redis process on selected loopback port")
                    return proc, shop, operator
            except RedisError:
                pass
            await asyncio.sleep(.05)
        pytest.fail("Disposable Redis did not start")
    except BaseException:
        proc.terminate()
        await asyncio.to_thread(proc.wait, 10)
        await shop.aclose()
        await operator.aclose()
        raise


async def stop_redis(proc, shop, operator):
    await shop.aclose()
    await operator.aclose()
    proc.terminate()
    await asyncio.to_thread(proc.wait, 10)
    assert proc.returncode == 0


async def test_real_acl_uses_only_app_permissions_and_persisted_backup(tmp_path):
    directory = tmp_path / "r"
    directory.mkdir()
    acl = tmp_path / "users.acl"
    result = await asyncio.to_thread(
        subprocess.run,
        ["sh", str(Path(__file__).parents[1] / "deploy/redis-users.sh")],
        env={**os.environ, "REDIS_PASSWORD": SHOP, "REDIS_ADMIN_PASSWORD": OPERATOR},
        capture_output=True, check=True,
    )
    assert SHOP.encode() not in result.stdout and OPERATOR.encode() not in result.stdout
    acl.write_bytes(result.stdout)
    proc, shop, operator = await start_redis(directory, acl)
    try:
        cfg = Settings(TOKEN, pilot_user_ids=frozenset({7}), admin_ids=frozenset({99}),
                       require_pilot=True, redis_url="redis://shop:placeholder@localhost/0")
        app = create_app(cfg, redis=shop)
        async with (app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                      base_url="http://test") as client):
            h = {"X-Telegram-Init-Data": signed(7)}
            admin = {"X-Telegram-Init-Data": signed(99)}
            payload = {"items": [{"product_id": "starter-pack", "quantity": 2}],
                       "idempotency_key": "test-key"}
            row = await client.post("/api/orders", headers=h, json=payload)
            assert row.status_code == 201, row.text
            order = row.json()
            assert (await client.get("/api/orders", headers=h)).json()["orders"] == [order]
            assert (await client.get("/api/admin/orders/pending", headers=admin)).json()["orders"] == [order]
            path = "/api/admin/orders/" + order["id"] + "/decision"
            assert (await client.post(path, headers=admin, json={"decision":"confirmed"})).status_code == 200
            assert (await client.get("/api/admin/orders/pending", headers=admin)).json() == {"orders": []}
            flags = (await operator.acl_getuser("default"))["flags"]
            assert "off" in flags and "on" not in flags and "nopass" not in flags
            anon = Redis(host="127.0.0.1", port=shop.connection_pool.connection_kwargs["port"])
            try:
                with pytest.raises(RedisError):
                    await anon.ping()
            finally:
                await anon.aclose()
            for denied in (shop.flushdb(), shop.config_set("maxmemory", "0"),
                           shop.set("unrelated:key", "value")):
                with pytest.raises(RedisError):
                    await denied
            await operator.config_set("maxmemory", "1")
            assert (await client.get("/healthz")).status_code == 503
            assert (await client.get("/api/orders", headers=h)).status_code == 200

        # Restart the ASGI application while Redis remains full. History
        # should stay available even when a write probe cannot succeed.
        restarted = create_app(cfg, redis=shop)
        async with (restarted.router.lifespan_context(restarted),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted),
                                      base_url="http://test") as client):
            assert (await client.get("/healthz")).status_code == 503
            history = (await client.get("/api/orders", headers=h)).json()["orders"]
            assert len(history) == 1 and history[0]["id"] == order["id"]
            assert (await client.post("/api/orders", headers=h, json={
                **payload, "idempotency_key": "not-created-when-full"
            })).status_code == 503
            assert (await client.get("/api/orders", headers=h)).json()["orders"] == history
            assert (await client.post("/api/orders", headers=h, json=payload)).json()["id"] == order["id"]
            await operator.config_set("maxmemory", "128mb")
            assert (await client.get("/healthz")).status_code == 200
    finally:
        await stop_redis(proc, shop, operator)

    # Backup the entire stopped data directory (Redis 7 multi-part AOF);
    # restore into a NEW directory and verify both order and idempotency record.
    restored = tmp_path / "restore"
    shutil.copytree(directory, restored, ignore=shutil.ignore_patterns("redis.sock", "redis.log"))
    proc, shop, operator = await start_redis(restored, acl)
    try:
        service = OrderService(shop, MockProductRepository(), ManualPaymentProvider())
        prior = await service.create(7, payload["items"], payload["idempotency_key"])
        assert prior.id == order["id"] and prior.status == "confirmed"
        assert await service.list_pending() == []
    finally:
        await stop_redis(proc, shop, operator)
