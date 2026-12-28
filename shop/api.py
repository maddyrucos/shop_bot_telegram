"""FastAPI API and optional production React static files."""
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import OutOfMemoryError, RedisError

from .admission import APIAdmission
from .catalog import MockProductRepository, Product
from .config import Settings
from .orders import (
    OrderCapacity,
    OrderConflict,
    OrderItem,
    OrderItemRequest,
    OrderNotFound,
    OrderService,
    OrderStatus,
    OrderUnavailable,
    OrderValidationError,
)
from .payments import ManualPaymentProvider


class Checkout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[OrderItemRequest] = Field(min_length=1, max_length=30)
    idempotency_key: str = Field(min_length=1, max_length=128)


class AdminDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["confirmed", "rejected"]


class CatalogResponse(BaseModel):
    products: list[Product]


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    status: OrderStatus
    items: list[OrderItem]
    total_minor: int
    currency: str
    payment_instructions: str
    created_at: datetime
    updated_at: datetime


class OrdersResponse(BaseModel):
    orders: list[OrderResponse]


def create_app(settings: Settings | None = None, *, redis: Redis | None = None) -> FastAPI:
    config = settings or Settings.from_env()
    client = redis if redis is not None else Redis.from_url(config.redis_url, decode_responses=True,
                                                           socket_timeout=5,
                                                           socket_connect_timeout=5,
                                                           max_connections=32)
    products = MockProductRepository()
    orders = OrderService(client, products, ManualPaymentProvider(),
                          max_orders_per_user=config.max_orders_per_user,
                          max_pending_orders=config.max_pending_orders)

    async def storage_readable():
        if not await client.ping():
            raise OrderUnavailable("Order storage is not readable")
        # GET checks the read ACL as well as credentials/connectivity.
        await client.get("telegram-shop:v1:health")

    async def storage_ready():
        # A PING-only health check cannot detect maxmemory/noeviction or denied
        # writes. A fixed ephemeral key does not grow the order keyspace.
        await storage_readable()
        if not await client.set(
            "telegram-shop:v1:health", "ok", ex=30
        ):
            raise OrderUnavailable("Order storage is not writable")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            try:
                await storage_ready()
            except OutOfMemoryError:
                # A full noeviction instance still serves existing orders.
                # Do not suppress auth/ACL, connection, or other startup failures.
                await storage_readable()
            yield
        finally:
            if redis is None:
                await client.aclose()

    app = FastAPI(title="Telegram shop demo", lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)

    app.add_middleware(APIAdmission, config=config)

    async def user_id(request: Request):
        uid = getattr(request.state, "telegram_user_id", None)
        if type(uid) is not int:
            raise HTTPException(401, "Откройте магазин из Telegram повторно")
        return uid

    async def admin_id(uid: Annotated[int, Depends(user_id)]):
        if uid not in config.admin_ids:
            raise HTTPException(403, "Требуются права администратора")
        return uid

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(_: Request, __: RequestValidationError):
        # Never reflect malformed client input (including unexpected secrets).
        return JSONResponse(status_code=422, content={"detail": "Некорректные данные запроса"})

    for error, status in [(OrderNotFound, 404), (OrderConflict, 409), (OrderCapacity, 429),
                          (OrderValidationError, 400), (OrderUnavailable, 503),
                          (RedisError, 503)]:
        async def handler(_: Request, exc: Exception, code: int = status):
            return JSONResponse(status_code=code, content={"detail":
                "Хранилище временно недоступно" if code == 503 else str(exc)})
        app.add_exception_handler(error, handler)

    @app.get("/healthz")
    async def health():
        await storage_ready()
        return {"status": "ok", "payment_mode": "manual_demo"}

    @app.get("/api/products", response_model=CatalogResponse)
    async def catalog(_: Annotated[int, Depends(user_id)]):
        return {"products": products.list()}

    @app.get("/api/orders", response_model=OrdersResponse)
    async def order_list(uid: Annotated[int, Depends(user_id)]):
        return {"orders": await orders.list(uid)}

    @app.post("/api/orders", response_model=OrderResponse, status_code=201)
    async def checkout(payload: Checkout, uid: Annotated[int, Depends(user_id)]):
        return await orders.create(uid, payload.items, payload.idempotency_key)

    @app.get("/api/orders/{order_id}", response_model=OrderResponse)
    async def order_detail(order_id: str, uid: Annotated[int, Depends(user_id)]):
        return await orders.get(uid, order_id)

    @app.get("/api/admin/orders/pending", response_model=OrdersResponse)
    async def pending_orders(_: Annotated[int, Depends(admin_id)]):
        return {"orders": await orders.list_pending()}

    @app.post("/api/admin/orders/{order_id}/decision", response_model=OrderResponse)
    async def decision(order_id: str, payload: AdminDecision, uid: Annotated[int, Depends(admin_id)]):
        return await orders.transition(uid, order_id, payload.decision)

    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if (dist / "index.html").is_file():
        @app.get("/", include_in_schema=False)
        async def index():
            return FileResponse(dist / "index.html")
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    return app
