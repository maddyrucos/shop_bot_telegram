"""Redis-backed order service; price snapshots and transitions are atomic."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError, WatchError

from .catalog import ProductRepository
from .payments import PaymentProvider

MAX_ITEMS = 30
MAX_QUANTITY = 99
MAX_LISTED_ORDERS = 100
MAX_ATTEMPTS = 16
_PREFIX = "telegram-shop:v1:"


class OrderError(Exception):
    """Base class for expected order-domain errors."""


class OrderNotFound(OrderError):
    """Order does not exist or is not owned by the requesting user."""


class OrderConflict(OrderError):
    """An existing order or idempotency key conflicts with the request."""


class OrderValidationError(OrderError):
    """Invalid order request or product selection."""


class OrderCapacity(OrderError):
    """Configured demo capacity is exhausted; existing orders remain readable."""


class OrderUnavailable(OrderError):
    """Storage unavailable or inconsistent; fail closed."""


class OrderStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class OrderItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")
    product_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    quantity: int = Field(strict=True, ge=1, le=MAX_QUANTITY)


class OrderItem(OrderItemRequest):
    name: str
    price_minor: int = Field(strict=True, gt=0)


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")
    id: str
    user_id: int
    status: OrderStatus = OrderStatus.PENDING
    items: list[OrderItem]
    total_minor: int
    currency: str
    payment_instructions: str
    created_at: datetime
    updated_at: datetime
    decided_by: int | None = None
    decided_at: datetime | None = None


class OrderService:
    def __init__(
        self, redis: Redis, products: ProductRepository, payment: PaymentProvider,
        *, max_orders_per_user: int = 100, max_pending_orders: int = 1000,
    ) -> None:
        self.redis = redis
        self.products = products
        self.payment = payment
        if not 1 <= max_orders_per_user <= 100 or not 1 <= max_pending_orders <= 10000:
            raise ValueError("Invalid order capacity")
        self.max_orders_per_user = max_orders_per_user
        self.max_pending_orders = max_pending_orders

    @staticmethod
    def _identity(user_id: int) -> None:
        if type(user_id) is not int or not 1 <= user_id <= 2**63 - 1:
            raise OrderValidationError("Invalid user ID")

    @staticmethod
    def _order_key(order_id: str) -> str:
        try:
            if str(UUID(order_id)) != order_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise OrderNotFound("Order not found") from None
        return _PREFIX + "order:" + order_id

    @staticmethod
    def _index_key(user_id: int) -> str:
        return _PREFIX + f"user:{user_id}:orders"

    @staticmethod
    def _pending_key() -> str:
        # Only the trusted administrator entrypoint can query this global index.
        # It is populated by the new schema's transactions, not a key-space scan.
        return _PREFIX + "pending-orders"

    @staticmethod
    def _idempotency_key(user_id: int, key: str) -> str:
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", key):
            raise OrderValidationError("Invalid idempotency key")
        digest = hashlib.sha256(key.encode()).hexdigest()
        return _PREFIX + f"user:{user_id}:idem:{digest}"

    @staticmethod
    def _normalize(items: list[OrderItemRequest | dict]) -> list[OrderItemRequest]:
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
            raise OrderValidationError("Order must contain between 1 and 30 products")
        try:
            validated = [OrderItemRequest.model_validate(item) for item in items]
        except ValidationError:
            raise OrderValidationError("Invalid product or quantity") from None
        if len({item.product_id for item in validated}) != len(validated):
            raise OrderValidationError("Duplicate products in order")
        return sorted(validated, key=lambda item: item.product_id)

    @staticmethod
    def _decode(raw: bytes | str | None) -> Order:
        if raw is None:
            raise OrderNotFound("Order not found")
        try:
            return Order.model_validate_json(raw)
        except (ValidationError, TypeError):
            raise OrderUnavailable("Order storage is inconsistent") from None

    def _build(self, user_id: int, requested: list[OrderItemRequest]) -> Order:
        snapshots: list[OrderItem] = []
        currencies: set[str] = set()
        for item in requested:
            product = self.products.get(item.product_id)
            if product is None:
                raise OrderValidationError("Unknown product")
            currencies.add(product.currency)
            snapshots.append(
                OrderItem(
                    product_id=product.id, quantity=item.quantity, name=product.name,
                    price_minor=product.price_minor,
                )
            )
        if len(currencies) != 1:
            raise OrderValidationError("Mixed currencies are not supported")
        total = sum(item.quantity * item.price_minor for item in snapshots)
        currency = currencies.pop()
        order_id = str(uuid4())
        now = datetime.now(UTC)
        return Order(
            id=order_id, user_id=user_id, items=snapshots, total_minor=total,
            currency=currency,
            payment_instructions=self.payment.instructions(
                order_id=order_id, total_minor=total, currency=currency,
            ),
            created_at=now, updated_at=now,
        )

    async def create(
        self, user_id: int, items: list[OrderItemRequest | dict], idempotency_key: str
    ) -> Order:
        """Same user/key/cart returns the same order, even after catalog changes."""
        self._identity(user_id)
        requested = self._normalize(items)
        key = self._idempotency_key(user_id, idempotency_key)
        fingerprint = hashlib.sha256(
            json.dumps([item.model_dump() for item in requested], sort_keys=True).encode()
        ).hexdigest()
        try:
            for _ in range(MAX_ATTEMPTS):
                try:
                    async with self.redis.pipeline(transaction=True) as pipe:
                        await pipe.watch(key)
                        previous = await pipe.get(key)
                        if previous is not None:
                            try:
                                record = json.loads(previous)
                                if record["fingerprint"] != fingerprint:
                                    raise OrderConflict("Idempotency key belongs to a different cart")
                                order_key = self._order_key(record["order_id"])
                                order = self._decode(await pipe.get(order_key))
                            except (ValueError, TypeError, KeyError, OrderNotFound):
                                raise OrderUnavailable("Order storage is inconsistent") from None
                            if order.user_id != user_id or order.id != record["order_id"]:
                                raise OrderUnavailable("Order storage is inconsistent")
                            return order
                        order = self._build(user_id, requested)
                        order_key = self._order_key(order.id)
                        index_key = self._index_key(user_id)
                        pending_key = self._pending_key()
                        await pipe.watch(order_key, index_key, pending_key)
                        # Avoid partial EXEC effects on unexpected data types. All
                        # watched keys are unchanged until the transaction commits.
                        if await pipe.exists(order_key):
                            continue
                        index_type = await pipe.type(index_key)
                        if index_type not in ("none", "list", b"none", b"list"):
                            raise OrderUnavailable("Order storage is inconsistent")
                        pending_type = await pipe.type(pending_key)
                        if pending_type not in ("none", "zset", b"none", b"zset"):
                            raise OrderUnavailable("Pending order index is inconsistent")
                        # Check both quotas inside the same watched transaction as
                        # creation. An idempotent retry was handled above, even at capacity.
                        if (await pipe.llen(index_key) >= self.max_orders_per_user
                                or await pipe.zcard(pending_key) >= self.max_pending_orders):
                            raise OrderCapacity("Достигнут лимит тестовых заказов")
                        pipe.multi()
                        pipe.set(order_key, order.model_dump_json())
                        pipe.set(key, json.dumps({"order_id": order.id, "fingerprint": fingerprint}))
                        pipe.lpush(index_key, order.id)
                        pipe.zadd(pending_key, {order.id: order.created_at.timestamp()})
                        await pipe.execute()
                        return order
                except WatchError:
                    continue
        except RedisError:
            raise OrderUnavailable("Order storage is unavailable") from None
        raise OrderUnavailable("Concurrent updates; retry with the same idempotency key")

    async def list(self, user_id: int) -> list[Order]:
        """Return at most 100 newest orders, never another user's order."""
        self._identity(user_id)
        try:
            raw_ids = await self.redis.lrange(self._index_key(user_id), 0, MAX_LISTED_ORDERS - 1)
            if not raw_ids:
                return []
            ids = [item.decode() if isinstance(item, bytes) else item for item in raw_ids]
            keys = [self._order_key(item) for item in ids]
            rows = await self.redis.mget(keys)
            result = [self._decode(row) for row in rows]
            if any(order.user_id != user_id or order.id != order_id
                   for order_id, order in zip(ids, result, strict=True)):
                raise OrderUnavailable("Order index is inconsistent")
            return result
        except (OrderNotFound, UnicodeError):
            raise OrderUnavailable("Order index is inconsistent") from None
        except RedisError:
            raise OrderUnavailable("Order storage is unavailable") from None

    async def list_pending(self) -> list[Order]:
        """Administrator-only caller: return up to 100 oldest indexed pending orders.

        Authorization belongs to the API/bot. Do not expose this service method to
        customers. The index covers orders created under this schema; an existing
        populated pre-index database would require an explicit migration. No
        unbounded scan is performed.
        """
        key = self._pending_key()
        try:
            for _ in range(MAX_ATTEMPTS):
                try:
                    async with self.redis.pipeline(transaction=True) as pipe:
                        await pipe.watch(key)
                        raw_ids = await pipe.zrange(key, 0, MAX_LISTED_ORDERS - 1)
                        if not raw_ids:
                            return []
                        ids = [item.decode() if isinstance(item, bytes) else item
                               for item in raw_ids]
                        keys = [self._order_key(item) for item in ids]
                        # WATCH ensures the indexed IDs and records describe one
                        # consistent snapshot, despite concurrent admin decisions.
                        pipe.multi()
                        pipe.mget(keys)
                        rows, = await pipe.execute()
                        result = [self._decode(row) for row in rows]
                        if any(order.id != item or order.status != OrderStatus.PENDING
                               for item, order in zip(ids, result, strict=True)):
                            raise OrderUnavailable("Pending order index is inconsistent")
                        return result
                except WatchError:
                    continue
        except (OrderNotFound, UnicodeError):
            raise OrderUnavailable("Pending order index is inconsistent") from None
        except RedisError:
            raise OrderUnavailable("Order storage is unavailable") from None
        raise OrderUnavailable("Concurrent updates; retry pending order list")

    async def get(self, user_id: int, order_id: str) -> Order:
        self._identity(user_id)
        try:
            order = self._decode(await self.redis.get(self._order_key(order_id)))
            if order.id != order_id:
                raise OrderUnavailable("Order storage is inconsistent")
            if order.user_id != user_id:
                raise OrderNotFound("Order not found")
            return order
        except RedisError:
            raise OrderUnavailable("Order storage is unavailable") from None

    async def transition(
        self, admin_id: int, order_id: str, decision: OrderStatus | str
    ) -> Order:
        """Authorized admin caller only: pending -> confirmed/rejected exactly once.

        The API/bot must authorize numeric admin IDs before calling this method.
        An identical terminal decision is idempotent and preserves the original
        decision timestamp and administrator ID; changing it is a conflict.
        """
        self._identity(admin_id)
        key = self._order_key(order_id)
        pending_key = self._pending_key()
        try:
            target = OrderStatus(decision)
        except (ValueError, TypeError):
            raise OrderValidationError("Invalid payment decision") from None
        if target == OrderStatus.PENDING:
            raise OrderValidationError("Payment decision must be confirmed or rejected")
        try:
            for _ in range(MAX_ATTEMPTS):
                try:
                    async with self.redis.pipeline(transaction=True) as pipe:
                        await pipe.watch(key, pending_key)
                        order = self._decode(await pipe.get(key))
                        if order.id != order_id:
                            raise OrderUnavailable("Order storage is inconsistent")
                        if order.status == target:
                            return order
                        if order.status != OrderStatus.PENDING:
                            raise OrderConflict("Order already has a different terminal decision")
                        pending_type = await pipe.type(pending_key)
                        if pending_type not in ("none", "zset", b"none", b"zset"):
                            raise OrderUnavailable("Pending order index is inconsistent")
                        now = datetime.now(UTC)
                        updated = order.model_copy(update={
                            "status": target, "updated_at": now,
                            "decided_by": admin_id, "decided_at": now,
                        })
                        pipe.multi()
                        pipe.set(key, updated.model_dump_json())
                        pipe.zrem(pending_key, order.id)
                        await pipe.execute()
                        return updated
                except WatchError:
                    continue
        except RedisError:
            raise OrderUnavailable("Order storage is unavailable") from None
        raise OrderUnavailable("Concurrent updates; retry the same decision")
