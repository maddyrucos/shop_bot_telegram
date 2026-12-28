"""aiogram 3 entrypoint. Admin decisions use immutable Telegram numeric IDs."""
import asyncio

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from redis.asyncio import Redis
from redis.exceptions import RedisError

from .catalog import MockProductRepository
from .config import Settings
from .orders import OrderError, OrderService
from .payments import ManualPaymentProvider


def build_router(settings: Settings, orders: OrderService) -> Router:
    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    # Closed pilot: unknown accounts cannot trigger outgoing Telegram replies.
    router.message.filter(lambda message: message.from_user is not None
                          and settings.allows(message.from_user.id))

    @router.message(CommandStart())
    async def start(message: Message):
        if not message.from_user or not settings.allows(message.from_user.id):
            return
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Открыть магазин", web_app=WebAppInfo(url=settings.webapp_url))
        ]])
        await message.answer("Добро пожаловать! Откройте демонстрационный магазин. "
                             "Оплата тестовая, реальные деньги не принимаются.",
                             reply_markup=keyboard)

    @router.message(Command("admin"))
    async def admin(message: Message):
        if message.from_user and message.from_user.id in settings.admin_ids:
            await message.answer("Ручная проверка тестового заказа:\n"
                                 "/pending — ожидающие заказы\n"
                                 "/confirm ID_заказа — подтвердить\n/reject ID_заказа — отклонить")
        else:
            await message.answer("Нет доступа.")

    @router.message(Command("pending"))
    async def pending(message: Message):
        if not message.from_user or message.from_user.id not in settings.admin_ids:
            await message.answer("Нет доступа.")
            return
        try:
            rows = await orders.list_pending()
        except (OrderError, RedisError):
            await message.answer("Хранилище временно недоступно.")
            return
        if not rows:
            await message.answer("Нет заказов, ожидающих подтверждения.")
            return
        # Keep each Telegram message well below the 4096-character limit.
        # Full UUIDs are provided for copy/paste into the admin command.
        for start in range(0, len(rows), 15):
            lines = ["Тестовые заказы, ожидающие подтверждения:"]
            for row in rows[start:start + 15]:
                amount = f"{row.total_minor // 100}.{row.total_minor % 100:02d}"
                lines.append(f"{row.id} — {amount} {row.currency}")
            await message.answer("\n".join(lines))
        await message.answer("Действия: /confirm ID_заказа или /reject ID_заказа.")

    @router.message(Command("confirm", "reject"))
    async def decide(message: Message, command: CommandObject):
        if not message.from_user or message.from_user.id not in settings.admin_ids:
            await message.answer("Нет доступа.")
            return
        if not command.args:
            await message.answer("Укажите ID заказа.")
            return
        try:
            order = await orders.transition(message.from_user.id, command.args.strip(),
                                            "confirmed" if command.command == "confirm" else "rejected")
            await message.answer(f"Заказ {order.id}: {order.status.value}. Это тестовая операция.")
        except OrderError as exc:
            await message.answer(str(exc))
        except RedisError:
            await message.answer("Хранилище временно недоступно.")

    return router


async def run():
    settings = Settings.from_env()
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5,
                           socket_connect_timeout=5, max_connections=32)
    try:
        await redis.ping()
        bot = Bot(settings.bot_token)
        dispatcher = Dispatcher()
        dispatcher.include_router(build_router(settings, OrderService(
            redis, MockProductRepository(), ManualPaymentProvider(),
            max_orders_per_user=settings.max_orders_per_user,
            max_pending_orders=settings.max_pending_orders)))
        async with bot.session:
            await dispatcher.start_polling(bot, close_bot_session=False, tasks_concurrency_limit=16)
    finally:
        await redis.aclose()


def main():
    asyncio.run(run())
