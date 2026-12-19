"""FairPrice AI — Telegram Bot (@fairprice_ai_bot).

Yengil, qo'shimcha og'ir kutubxonasiz (faqat httpx) ishlaydi.
Buyruqlar:
  /start                     — qisqa tanishuv va buyruqlar
  /search <tovar>            — eng arzon do'konlarni topish
  /deals                     — faqat tasdiqlangan halol chegirmalar
  /alert <product_id> <narx> — narx tushganda bildirishnoma yoqish
  /report <pid> <sid> <izoh> — soxta chegirma / noto'g'ri narx haqida shikoyat

Ishga tushirish:
  TELEGRAM_BOT_TOKEN=... FAIRPRICE_API_URL=http://localhost:8000 python -m bot.fairprice_bot
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable

import httpx

log = logging.getLogger("fairprice.bot")
API_BASE = os.getenv("FAIRPRICE_API_URL", "http://localhost:8000").rstrip("/")


def _fmt_som(n: int | float) -> str:
    return f"{int(round(n)):,}".replace(",", " ") + " so'm"


def handle_command(
    text: str,
    chat_id: str | int,
    api_get: Callable[[str, dict[str, Any] | None], dict[str, Any]],
    api_post: Callable[[str, dict[str, Any]], dict[str, Any]],
) -> str:
    raw = (text or "").strip()
    if not raw or raw.startswith("/start") or raw.startswith("/help"):
        return (
            "FairPrice AI botiga xush kelibsiz!\n"
            "Buyruqlar:\n"
            "• /search <tovar> — eng arzon narxlarni topish (masalan: /search sut)\n"
            "• /deals — tasdiqlangan halol chegirmalar\n"
            "• /alert <product_id> <narx> — narx tushganda xabar olish\n"
            "• /report <product_id> <store_id> <izoh> — narx/chegirma haqida shikoyat"
        )

    cmd, _, arg = raw.partition(" ")
    cmd = cmd.lower().split("@", 1)[0]
    arg = arg.strip()

    if cmd == "/search":
        if not arg:
            return "Tovar nomini kiriting. Misol: /search sut"
        data = api_get("/consumer/search", {"q": arg, "limit": 5})
        items = data.get("items") or []
        if not items:
            return f"«{arg}» bo'yicha tovar topilmadi."
        lines = [f"«{arg}» bo'yicha natijalar ({data.get('total', len(items))} ta):"]
        for it in items[:5]:
            pid = (it.get("variants") or [{}])[0].get("id", it.get("id"))
            lines.append(f"• {it['name']['uz']} [{pid}] — {_fmt_som(it['min_price'])} ({it['cheapest_store']})")
        return "\n".join(lines)

    if cmd == "/deals":
        data = api_get("/consumer/deals", {"limit": 5})
        items = data.get("items") or []
        if not items:
            return "Hozircha tasdiqlangan chegirmalar yo'q."
        lines = ["Tasdiqlangan halol chegirmalar:"]
        for it in items[:5]:
            lines.append(
                f"• {it['family']['name']['uz']} ({it['store']['name']}): "
                f"{_fmt_som(it['price'])} (-{it['discount_pct']}%)"
            )
        return "\n".join(lines)

    if cmd == "/alert":
        parts = arg.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return "Format: /alert <product_id> <maqsadli_narx>\nMisol: /alert p0001 12000"
        pid, target = parts[0], int(parts[1])
        res = api_post("/consumer/alerts", {
            "product_id": pid, "target_price": target, "channel": "telegram", "contact": f"tg:{chat_id}",
        })
        if res.get("triggered_now"):
            return f"Bildirishnoma yaratildi ({res['id']}). Hozirning o'zida eng arzon narx {_fmt_som(res['current_min_price'])}!"
        return f"Bildirishnoma yoqildi ({res['id']}): {pid} narxi {_fmt_som(target)} ga tushsa xabar beramiz."

    if cmd == "/report":
        parts = arg.split(maxsplit=2)
        if len(parts) < 3:
            return "Format: /report <product_id> <store_id> <izoh>\nMisol: /report p0001 s01 Chegirma soxta"
        pid, sid, note = parts
        res = api_post("/consumer/reports", {
            "product_id": pid, "store_id": sid, "kind": "FAKE_DISCOUNT", "note": note,
        })
        extra = f" Inspektor navbatiga yuborildi ({res['violation_id']})." if res.get("escalated") else ""
        return f"Murojaatingiz qabul qilindi (#{res['report']['id']}, jami: {res['pair_reports_count']} ta).{extra}"

    return "Noma'lum buyruq. /help yozib mavjud buyruqlarni ko'ring."


def run_polling(token: str, api_base: str = API_BASE) -> None:
    tg = httpx.Client(base_url=f"https://api.telegram.org/bot{token}", timeout=35.0)
    api = httpx.Client(base_url=api_base, timeout=15.0)
    offset = 0
    log.info("FairPrice Telegram bot started against %s", api_base)
    try:
        while True:
            try:
                resp = tg.get("/getUpdates", params={"offset": offset, "timeout": 25}).json()
                for upd in resp.get("result") or []:
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    chat_id = (msg.get("chat") or {}).get("id")
                    text = msg.get("text")
                    if not chat_id or not text:
                        continue
                    try:
                        reply = handle_command(
                            text,
                            chat_id,
                            lambda p, params: api.get(p, params=params).raise_for_status().json(),
                            lambda p, payload: api.post(p, json=payload).raise_for_status().json(),
                        )
                    except httpx.HTTPStatusError as exc:
                        reply = f"Xatolik ({exc.response.status_code}): ma'lumot topilmadi yoki noto'g'ri format."
                    except Exception:  # noqa: BLE001
                        log.exception("Failed handling bot message")
                        reply = "Vaqtincha server xatosi. Birozdan keyin urinib ko'ring."
                    tg.post("/sendMessage", json={"chat_id": chat_id, "text": reply})
            except Exception:  # noqa: BLE001
                log.exception("Polling error")
                time.sleep(3)
    finally:
        tg.close()
        api.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not tok:
        raise SystemExit("TELEGRAM_BOT_TOKEN environment variable is required")
    run_polling(tok)
