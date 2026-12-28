"""CI-only browser smoke against the disposable Compose stack with a fake token.

Run with Playwright/Chromium installed. No Telegram server is contacted: the
official script is stubbed for this test and initData is HMAC-signed with the
obviously synthetic CI token. Do not run against user data.
"""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
TOKEN = "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def signed(user_id):
    values = {"auth_date": str(int(time.time())),
              "user": json.dumps({"id": user_id, "first_name": "CI"})}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    return urlencode({**values,
                      "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


def api(path, uid, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(BASE + path, data=data,
                      headers={"X-Telegram-Init-Data": signed(uid),
                               "Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def main():
    assert api("/api/orders", 7) == {"orders": []}, "Use a fresh disposable CI Redis only"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("https://telegram.org/**", lambda route: route.fulfill(
            status=200, content_type="application/javascript", body=""))
        page.add_init_script(
            "window.Telegram={WebApp:{initData:" + json.dumps(signed(7))
            + ", ready(){}, expand(){}}};"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE)
        page.get_by_role("button", name="Добавить Стартовый набор").click()
        page.get_by_role("button", name="Корзина").click()
        page.get_by_role("button", name="Оформить заказ").click()
        page.get_by_text("Ожидает подтверждения", exact=True).wait_for()
        rows = api("/api/orders", 7)["orders"]
        assert len(rows) == 1 and rows[0]["total_minor"] == 19_900
        assert api(f"/api/admin/orders/{rows[0]['id']}/decision", 99,
                   {"decision": "confirmed"})["status"] == "confirmed"
        page.get_by_role("button", name="Обновить").click()
        page.get_by_text("Подтверждён", exact=True).wait_for()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
