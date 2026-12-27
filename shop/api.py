"""FastAPI API and optional production React static files."""
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from .auth import InitDataError, verify_init_data
from .catalog import MockProductRepository, Product
from .config import Settings
from .orders import (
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
                                                           socket_connect_timeout=5)
    products = MockProductRepository()
    orders = OrderService(client, products, ManualPaymentProvider())

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            await client.ping()
            yield
        finally:
            if redis is None:
                await client.aclose()

    app = FastAPI(title="Telegram shop demo", lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)

    async def user_id(init_data: Annotated[str | None, Header(alias="X-Telegram-Init-Data")] = None):
        try:
            return verify_init_data(init_data or "", config.bot_token, config.auth_ttl_seconds)
        except InitDataError:
            raise HTTPException(401, "Откройте магазин из Telegram повторно") from None

    async def admin_id(uid: Annotated[int, Depends(user_id)]):
        if uid not in config.admin_ids:
            raise HTTPException(403, "Требуются права администратора")
        return uid

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    for error, status in [(OrderNotFound, 404), (OrderConflict, 409),
                          (OrderValidationError, 400), (OrderUnavailable, 503),
                          (RedisError, 503)]:
        async def handler(_: Request, exc: Exception, code: int = status):
            return JSONResponse(status_code=code, content={"detail":
                "Хранилище временно недоступно" if code == 503 else str(exc)})
        app.add_exception_handler(error, handler)

    @app.get("/healthz")
    async def health():
        await client.ping()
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
