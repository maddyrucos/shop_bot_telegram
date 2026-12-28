"""Authenticate raw Telegram Mini App initData using Telegram's documented HMAC."""
import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qsl


class InitDataError(ValueError):
    pass


def verify_init_data(raw: str, token: str, ttl: int, *, now: int | None = None) -> int:
    try:
        if not raw or len(raw.encode()) > 16384:
            raise ValueError("Missing or oversized initData")
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True,
                          max_num_fields=40, encoding="utf-8", errors="strict")
        # Telegram fields are scalar or JSON-serialized. Reject ambiguous field
        # boundaries before building the newline-delimited signed representation.
        if any(not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", key)
               or "\n" in value or "\r" in value or "\x00" in value
               for key, value in pairs):
            raise ValueError("Invalid initData field")
        data = dict(pairs)
        if len(pairs) != len(data):
            raise ValueError("Duplicate initData fields")
        given = data.pop("hash")
        if not re.fullmatch(r"[a-f0-9]{64}", given):
            raise ValueError("Invalid hash")
        check = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(given, expected):
            raise ValueError("Invalid signature")
        if not re.fullmatch(r"[0-9]{1,12}", data["auth_date"]):
            raise ValueError("Invalid auth_date")
        auth_date = int(data["auth_date"])
        current = int(time.time()) if now is None else now
        if auth_date > current + 30 or current - auth_date > ttl:
            raise ValueError("Expired initData")
        user = json.loads(data["user"])
        user_id = user["id"]
        if type(user_id) is not int or not 1 <= user_id < 2**52:
            raise ValueError("Invalid user ID")
        return user_id
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise InitDataError("Invalid or expired Telegram initData") from exc
