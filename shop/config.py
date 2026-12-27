"""Server settings. Tokens are never exposed to the front end."""
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(repr=False)
    webapp_url: str = "https://example.test/"
    redis_url: str = field(default="redis://localhost:6379/0", repr=False)
    admin_ids: frozenset[int] = frozenset()
    auth_ttl_seconds: int = 3600
    pilot_user_ids: frozenset[int] = frozenset()
    require_pilot: bool = False
    max_orders_per_user: int = 100
    max_pending_orders: int = 1000

    def __post_init__(self):
        if not re.fullmatch(r"[1-9][0-9]{0,15}:[A-Za-z0-9_-]{20,128}", self.bot_token):
            raise ValueError("BOT_TOKEN must be a valid BotFather token format")
        url = urlsplit(self.webapp_url)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError("WEBAPP_URL must be an HTTPS URL")
        if not 60 <= self.auth_ttl_seconds <= 86400:
            raise ValueError("AUTH_TTL_SECONDS must be between 60 and 86400")
        for ids in (self.admin_ids, self.pilot_user_ids):
            if len(ids) > 200 or any(type(i) is not int or not 1 <= i < 2**52 for i in ids):
                raise ValueError("User allowlists must contain at most 200 numeric Telegram IDs")
        if self.require_pilot and not self.pilot_user_ids:
            raise ValueError("PILOT_USER_IDS must be configured for a VPS demo pilot")
        if not 1 <= self.max_orders_per_user <= 100:
            raise ValueError("MAX_ORDERS_PER_USER must be between 1 and 100")
        if not 1 <= self.max_pending_orders <= 10000:
            raise ValueError("MAX_PENDING_ORDERS must be between 1 and 10000")
        redis = urlsplit(self.redis_url)
        if redis.scheme not in ("redis", "rediss") or not redis.hostname or redis.fragment:
            raise ValueError("REDIS_URL must be a Redis or TLS Redis URL")
        if self.require_pilot and (not redis.username or not redis.password):
            raise ValueError("VPS pilot requires an authenticated named Redis user")

    def allows(self, user_id: int) -> bool:
        return (not self.require_pilot and not self.pilot_user_ids
                or user_id in self.pilot_user_ids or user_id in self.admin_ids)

    @classmethod
    def from_env(cls):
        load_dotenv()
        return cls(
            bot_token=os.environ.get("BOT_TOKEN", ""),
            webapp_url=os.environ.get("WEBAPP_URL", ""),
            redis_url=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
            admin_ids=frozenset(int(i.strip()) for i in os.environ.get("ADMIN_IDS", "").split(",")
                                if i.strip()),
            auth_ttl_seconds=int(os.environ.get("AUTH_TTL_SECONDS", "3600")),
            pilot_user_ids=frozenset(int(i.strip()) for i in
                                     os.environ.get("PILOT_USER_IDS", "").split(",")
                                     if i.strip()),
            require_pilot=_bool_env("SHOP_REQUIRE_PILOT", "false"),
            max_orders_per_user=int(os.environ.get("MAX_ORDERS_PER_USER", "100")),
            max_pending_orders=int(os.environ.get("MAX_PENDING_ORDERS", "1000")),
        )


def _bool_env(name: str, default: str) -> bool:
    raw = os.environ.get(name, default).lower()
    if raw not in ("true", "false"):
        raise ValueError(f"{name} must be true or false")
    return raw == "true"
