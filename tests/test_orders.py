"""Transactional order tests; run against an isolated real Redis if configured."""

import asyncio
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis
from redis.asyncio import Redis

from shop import orders as order_module
from shop.catalog import MockProductRepository
from shop.orders import (
    OrderConflict,
    OrderNotFound,
    OrderService,
    OrderStatus,
    OrderValidationError,
)
from shop.payments import ManualPaymentProvider


@pytest_asyncio.fixture
async def redis(monkeypatch):
    # The optional live integration path uses an isolated random prefix.
    # No FLUSHDB, existing keys or production services are touched.
    prefix = f"telegram-shop:test:{uuid4()}:"
    monkeypatch.setattr(order_module, "_PREFIX", prefix)
    url = os.environ.get("TEST_REDIS_URL")
    client = Redis.from_url(url, decode_responses=True) if url else FakeRedis(decode_responses=True)
    await client.ping()
    try:
        yield client
    finally:
        if url:
            keys = [key async for key in client.scan_iter(match=prefix + "*")]
            if keys:
                await client.delete(*keys)
        await client.aclose()


@pytest.fixture
def service(redis):
    return OrderService(redis, MockProductRepository(), ManualPaymentProvider())


def item(product_id="starter-pack", quantity=1):
    return {"product_id": product_id, "quantity": quantity}


async def test_order_prices_snapshot_and_persist(redis, service):
    order = await service.create(1, [item(quantity=3), item("wallpaper-pack", 2)], "first-order")
    assert order.status == OrderStatus.PENDING
    assert order.total_minor == 19_900 * 3 + 9_900 * 2
    assert order.currency == "RUB"
    assert "Не переводите деньги" in order.payment_instructions
    assert {line.name for line in order.items} == {"Стартовый набор", "Коллекция обоев"}
    # A new service instance uses Redis, not local memory.
    second = OrderService(redis, MockProductRepository(), ManualPaymentProvider())
    assert await second.get(1, order.id) == order
    assert await second.list(1) == [order]
    assert await second.list(2) == []
    with pytest.raises(OrderNotFound):
        await second.get(2, order.id)


@pytest.mark.parametrize(
    "cart",
    [
        [],
        [item("not-found")],
        [item(quantity=0)],
        [item(quantity=100)],
        [item(quantity=True)],
        [item(quantity="1")],
        [item(), item()],
        [{**item(), "price_minor": 1}],
    ],
)
async def test_invalid_or_tampered_checkout(cart, service):
    with pytest.raises(OrderValidationError):
        await service.create(1, cart, "bad")
    assert await service.list(1) == []


async def test_idempotency_matches_cart_and_user(service):
    cart = [item(), item("wallpaper-pack", 2)]
    first = await service.create(1, cart, "same")
    assert (await service.create(1, cart[::-1], "same")).id == first.id
    with pytest.raises(OrderConflict):
        await service.create(1, [item(quantity=2)], "same")
    another_user = await service.create(2, cart, "same")
    assert another_user.id != first.id
    assert len(await service.list(1)) == len(await service.list(2)) == 1


async def test_concurrent_idempotent_creation_is_atomic(service):
    results = await asyncio.gather(
        *(service.create(1, [item()], "race") for _ in range(12))
    )
    assert len({order.id for order in results}) == 1
    assert len(await service.list(1)) == 1


async def test_concurrent_distinct_creates_preserve_all_index_entries(service):
    results = await asyncio.gather(
        *(service.create(1, [item()], f"distinct-{i}") for i in range(8))
    )
    stored = await service.list(1)
    assert len(stored) == len(results)
    assert {order.id for order in stored} == {order.id for order in results}


async def test_terminal_decision_idempotent_and_audited(service):
    pending = await service.create(2, [item()], "payment")
    paid = await service.transition(123, pending.id, "confirmed")
    assert paid.status == OrderStatus.CONFIRMED
    assert paid.decided_by == 123 and paid.decided_at == paid.updated_at
    assert paid.total_minor == pending.total_minor
    assert paid.items == pending.items
    assert await service.transition(124, pending.id, "confirmed") == paid
    with pytest.raises(OrderConflict):
        await service.transition(123, pending.id, "rejected")
    assert await service.get(2, pending.id) == paid
    assert await service.create(2, [item()], "payment") == paid


async def test_competing_decisions_have_single_terminal_winner(service):
    pending = await service.create(2, [item()], "decision-race")
    results = await asyncio.gather(
        service.transition(123, pending.id, "rejected"),
        service.transition(124, pending.id, "confirmed"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, OrderConflict) for result in results) == 1
    winner = next(result for result in results if not isinstance(result, Exception))
    assert await service.get(2, pending.id) == winner
    assert winner.status in {OrderStatus.CONFIRMED, OrderStatus.REJECTED}
    assert winner.decided_by in {123, 124}


async def test_invalid_decision_and_unknown_order(service):
    pending = await service.create(2, [item()], "payment")
    with pytest.raises(OrderValidationError):
        await service.transition(123, pending.id, "pending")
    with pytest.raises(OrderNotFound):
        await service.transition(123, str(uuid4()), "confirmed")
    assert (await service.get(2, pending.id)).status == OrderStatus.PENDING


async def test_admin_pending_discovery_lists_all_users_but_only_pending(service):
    assert await service.list_pending() == []
    first = await service.create(1, [item()], "first")
    second = await service.create(2, [item()], "second")
    third = await service.create(3, [item()], "third")
    assert await service.list_pending() == [first, second, third]
    await service.transition(123, first.id, "confirmed")
    await service.transition(123, third.id, "rejected")
    assert await service.list_pending() == [second]
    # Idempotent replay/terminal retries must never recreate pending entries.
    await service.create(1, [item()], "first")
    await service.transition(123, first.id, "confirmed")
    assert await service.list_pending() == [second]


async def test_pending_discovery_remains_correct_under_concurrency(service):
    orders = await asyncio.gather(
        *(service.create(i + 1, [item()], "new") for i in range(10))
    )
    assert {order.id for order in await service.list_pending()} == {o.id for o in orders}
    await asyncio.gather(
        *(service.transition(123, order.id, "confirmed") for order in orders[:5])
    )
    assert {order.id for order in await service.list_pending()} == {o.id for o in orders[5:]}


async def test_pending_discovery_is_bounded(service):
    for i in range(102):
        await service.create(i // 100 + 1, [item()], f"pending-{i}")
    first_page = await service.list_pending()
    assert len(first_page) == 100
    await service.transition(123, first_page[0].id, "rejected")
    second_page = await service.list_pending()
    assert len(second_page) == 100


async def test_atomic_capacity_race_and_idempotent_retry(redis):
    from shop.orders import OrderCapacity

    limited = OrderService(redis, MockProductRepository(), ManualPaymentProvider(),
                           max_orders_per_user=2, max_pending_orders=2)
    results = await asyncio.gather(
        *(limited.create(1, [item()], f"quota-{i}") for i in range(8)),
        return_exceptions=True,
    )
    accepted = [(i, o) for i, o in enumerate(results) if not isinstance(o, Exception)]
    assert len(accepted) == 2
    assert all(isinstance(o, OrderCapacity) for o in results if isinstance(o, Exception))
    i, first = accepted[0]
    assert (await limited.create(1, [item()], f"quota-{i}")).id == first.id
    with pytest.raises(OrderCapacity):
        await limited.create(2, [item()], "new-user")
    await limited.transition(99, first.id, "rejected")
    assert (await limited.create(2, [item()], "new-user")).user_id == 2
    with pytest.raises(OrderCapacity):
        await limited.create(1, [item()], "other")


async def test_corrupted_order_id_fails_closed(redis, service):
    from shop.orders import OrderUnavailable

    order = await service.create(7, [item()], "test")
    corrupted = order.model_copy(update={"id": str(uuid4())})
    await redis.set(service._order_key(order.id), corrupted.model_dump_json())
    for operation in (service.get(7, order.id), service.list(7),
                      service.create(7, [item()], "test"),
                      service.transition(99, order.id, "confirmed")):
        with pytest.raises(OrderUnavailable):
            await operation
