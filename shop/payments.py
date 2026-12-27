"""Payment provider boundary. Manual mode is explicitly a simulation."""

from typing import Protocol


class PaymentProvider(Protocol):
    """Provide instructions without collecting financial credentials."""

    def instructions(self, *, order_id: str, total_minor: int, currency: str) -> str: ...


class ManualPaymentProvider:
    """Demo provider: an administrator simulates confirmation or rejection.

    Never accepts money or bank card data. Real digital goods in Telegram
    require a compliant Telegram Stars integration.
    """

    def instructions(self, *, order_id: str, total_minor: int, currency: str) -> str:
        return (
            "Тестовая ручная оплата. Не переводите деньги и не вводите банковские данные. "
            f"Номер заказа: {order_id}. "
            "Администратор может имитировать подтверждение или отклонение оплаты. "
            "Реальные деньги не списываются, цифровые товары не выдаются."
        )
