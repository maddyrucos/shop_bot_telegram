"""Catalog interface and an immutable mock assortment for the test shop."""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class Product(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str
    description: str
    category: str
    price_minor: int = Field(strict=True, gt=0, le=100_000_000)
    currency: Literal["RUB"] = "RUB"
    image: str | None = None


class ProductRepository(Protocol):
    def list(self) -> list[Product]: ...

    def get(self, product_id: str) -> Product | None: ...


# No actual licenses, game keys, or deliverables are stored in the repository.
# All prices are simulated rubles/kopecks; payment mode must remain test-only.
MOCK_PRODUCTS = (
    Product(
        id="starter-pack",
        name="Стартовый набор",
        description="Демонстрационный набор цифровых бонусов для знакомства с магазином.",
        category="Игры",
        price_minor=19_900,
    ),
    Product(
        id="game-pass-demo",
        name="Игровой абонемент",
        description="Тестовый пример подписки. Настоящая подписка не предоставляется.",
        category="Игры",
        price_minor=59_900,
    ),
    Product(
        id="wallpaper-pack",
        name="Коллекция обоев",
        description="Демо-набор цифровых материалов для оформления рабочего стола.",
        category="Цифровые товары",
        price_minor=9_900,
    ),
    Product(
        id="creator-bundle",
        name="Набор для творчества",
        description="Пример цифрового набора. Используется только для тестирования заказа.",
        category="Цифровые товары",
        price_minor=34_900,
    ),
    Product(
        id="premium-demo",
        name="Премиум-пакет",
        description="Демонстрационный премиум-пакет без реальных преимуществ.",
        category="Подписки",
        price_minor=79_900,
    ),
    Product(
        id="monthly-demo",
        name="Подписка на месяц",
        description="Тестовая месячная подписка без списаний и автопродления.",
        category="Подписки",
        price_minor=29_900,
    ),
)


class MockProductRepository:
    def __init__(self) -> None:
        self._products = {product.id: product for product in MOCK_PRODUCTS}

    def list(self) -> list[Product]:
        return list(self._products.values())

    def get(self, product_id: str) -> Product | None:
        return self._products.get(product_id)
