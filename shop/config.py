"""Server settings. Tokens are never exposed to the front end."""
import os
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

    def __post_init__(self):
        if not self.bot_token.strip():
            raise ValueError("BOT_TOKEN is required")
        url = urlsplit(self.webapp_url)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError("WEBAPP_URL must be an HTTPS URL")
        if not 60 <= self.auth_ttl_seconds <= 86400:
            raise ValueError("AUTH_TTL_SECONDS must be between 60 and 86400")
        if any(type(i) is not int or not 1 <= i < 2**52 for i in self.admin_ids):
            raise ValueError("ADMIN_IDS must contain numeric Telegram user IDs")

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
        )
