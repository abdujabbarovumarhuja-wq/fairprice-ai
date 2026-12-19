"""Генератор демо-набора v3: 420 товаров × 15 вымышленных магазинов, 31 день истории (шаг 12 ч), сценарии нарушений.

Все данные синтетические (source="demo"). Реальные бренды и магазины не используются.
Формат снимков совпадает с реальным (seller_id, sku_id, terms, флаги подтверждения),
поэтому ml.analyze считает их тем же кодом. Запуск: python -m demodata.generate
В ответе есть ground_truth — «лист ответов» ТОЛЬКО для оценки качества, детекторам его не передаём.
"""
from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from ml import notices as N
from ml.analyze import analyze
from ml.trusted import TERMS_CASH, derive_trusted_fields

from .catalog import build_products, r100 as _r100
from .stores import STORES as _STORES

SEED = 42
DEMO_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)  # «сейчас» внутри демо-набора
STEP = timedelta(hours=12)
HISTORY_STEPS = 60                      # 0..59 — история, 60 — текущий снимок (DEMO_NOW)
T0 = DEMO_NOW - HISTORY_STEPS * STEP    # ровно 30 суток до «сейчас»

# сколько предложений в каждом сценарии
N_FAKE, N_HONEST, N_NOTICE_OK, N_TOO_LATE, N_NO_NOTICE, N_SYNC, N_OUTLIER, N_PENDING = 24, 40, 30, 15, 20, 8, 20, 4
N_GOUGING = 25
# рассрочка (слой E) и остаток/«в корзинах» (слой F): сколько предложений в каждом сценарии
N_INSTALL_BAD, N_INSTALL_OK, N_SCARCITY, N_STOCK_OK = 18, 30, 22, 12
COUNTER_POINTS, COUNTER_STEP_H = 19, 4        # последние 72 часа, замер раз в 4 часа
HERO_ID = "p0027"  # Shokolad, 90 g   # демо-товар сайта покупателя (frontend/consumer-app: карточка «демо» и моки)

_PACK = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(kg|g|l|ml|dona)$")
# Фото товара: frontend/consumer/img/<slug названия товара>.jpg (kungaboqar-yogi.jpg). Старые файлы названы коротко —
# для них псевдонимы. Нет файла — заглушка (см. backend/app/demo.py::_image).
IMAGE_ALIASES = {"kungaboqar-yogi": "yog", "qora-choy": "choy", "telefon": "smartfon", "telefon-pro": "smartfon-pro",
                 "quloqchin": "simsiz-quloqchin", "kir-mashinasi": "kir-yuvish-mashinasi", "paratsetamol": "paratsetamol-500-mg",
                 "ibuprofen": "ibuprofen-200-mg", "drotaverin": "drotaverin-40-mg", "loratadin": "loratadin-10-mg",
                 "setirizin": "setirizin-10-mg", "omeprazol": "omeprazol-20-mg", "termometr": "elektron-termometr",
                 "tonometr": "qon-bosimi-olchagich", "burun-spreyi": "burun-spreyi-dengiz-suvi", "yotal-siropi": "yotal-siropi-osimlik"}


def _ts(i: int) -> datetime:
    return T0 + i * STEP


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


# Запасной список (если кеша AI нет): продукты, которые покупают поштучно — цена за штуку (dona), а не за кг.
PIECE_BASES = {"Tuxum", "Non", "Baton", "Lavash"}
UNITS_CACHE = Path(__file__).resolve().parents[1] / "backend" / "data" / "llm" / "units.json"
UNIT_CODES = ("kg", "L", "dona", "pack")


@lru_cache(maxsize=1)
def _ai_units() -> dict[str, str]:
    """Единица измерения по товару, определённая AI и проверенная в ml/units.py (кг / л / штука / упаковка). Нет файла — {}."""
    try:
        rows = json.loads(UNITS_CACHE.read_text(encoding="utf-8")).get("units", {})
    except (OSError, ValueError):
        return {}
    return {b: v["unit"] for b, v in rows.items() if isinstance(v, dict) and v.get("unit") in UNIT_CODES}


def _apply_unit(choice: str, unit: str, qty: float, food: bool) -> tuple[str, float]:
    """Единица AI применяется, только если она согласуется с фасовкой (иначе остаётся правило по фасовке)."""
    if choice in ("kg", "L"):
        return unit, qty                      # вес/объём берём из фасовки; несовместимое решение AI отсеяно в ml/units.py
    if choice == "dona":
        return "dona", (qty if unit == "dona" else 1)
    return "pack", 1


def _unit_qty(pack: str) -> tuple[str, float]:
    """'5 kg' -> ('kg', 5), '500 g' -> ('kg', 0.5), прочее -> ('dona', 1)."""
    m = _PACK.match(pack.strip())
    if not m:
        return "dona", 1
    q, u = float(m.group(1).replace(",", ".")), m.group(2)
    return {"kg": ("kg", q), "g": ("kg", q / 1000), "l": ("L", q), "ml": ("L", q / 1000), "dona": ("dona", q)}[u]


def image_slug(base_name: str) -> str:
    """'Kungaboqar yog'i' -> 'kungaboqar-yogi'; 'Wi-Fi router' -> 'wi-fi-router'."""
    return re.sub(r"[^a-z0-9]+", "-", base_name.lower().replace("'", "")).strip("-")


def _series(pid: str, sid: str, base: int, factor: float, steps: list, const: float) -> list[int]:
    rng = random.Random(f"{SEED}:{pid}:{sid}")
    out = []
    for i in range(HISTORY_STEPS + 1):
        level = 1.0
        for at, mult in steps:
            if i >= at:
                level *= mult
        out.append(_r100(base * factor * const * level * (1 + rng.uniform(-0.004, 0.004))))
    return out


def _offer(pid: str, sid: str, base: int, factor: float, plan: dict) -> dict:
    prices = _series(pid, sid, base, factor, plan.get("steps", []), plan.get("const", 1.0))
    old_price = None
    if plan.get("fake"):                              # фейковая скидка: «старая» цена = раздутая
        pre = _r100(base * factor)
        old_price, prices[-1] = prices[HISTORY_STEPS - 1], _r100(pre * 1.05)
    elif plan.get("honest"):                          # честная скидка: старая = минимум за 30 дней
        old_price = min(prices[:HISTORY_STEPS])
        prices[-1] = _r100(old_price * 0.9)
    seller, sku = f"demo:{sid}", f"demo:{pid}"
    snaps = [{"id": f"{pid}:{sid}:{i}", "ts": _ts(i), "price": prices[i], "old_price": None,
              "seller_id": seller, "sku_id": sku, "terms": TERMS_CASH} for i in range(HISTORY_STEPS)]
    last = {"id": f"{pid}:{sid}:{HISTORY_STEPS}", "ts": DEMO_NOW, "price": prices[-1], "old_price": old_price,
            "seller_id": seller, "sku_id": sku, "terms": TERMS_CASH}
    verdict = {"status": "NO_DISCOUNT", "reasons": [], "coverage": None}
    if old_price:
        t = derive_trusted_fields(snaps, DEMO_NOW, prices[-1], old_price, seller, sku)
        last.update(t)
        shown = round((old_price - prices[-1]) / old_price * 100)
        res = analyze(snaps + [last], shown_discount_pct=shown, discount_started_at=t["discount_started_at"],
                      discount_start_confirmed=t["discount_start_confirmed"],
                      history_complete_confirmed=t["history_complete_confirmed"])
        verdict = {"status": res["status"], "reasons": res["reasons"], "coverage": res["coverage"],
                   "shown_discount_pct": shown}
    return {"prices": prices, "old_price": old_price, "verdict": verdict}


def _notice(nid, kind, store, product, old, new, reason, submitted, effective, status, unit, extra=None):
    d = {"id": nid, "kind": kind, "store_id": store["id"], "store_name": store["name"],
         "product_id": product[0] if product else None, "product_name": product[1] if product else None,
         "old": old, "new": new, "unit": unit, "reason": reason,
         "submitted_at": _iso(submitted), "effective_at": _iso(effective), "status": status, "source": "demo"}
    d.update(extra or {})
    return d


def _match_notice(change: dict, notices: list[dict], *, commission: bool = False) -> dict:
    old_key, new_key = ("old_rate", "new_rate") if commission else ("old_price", "new_price")
    check = N.check_commission if commission else N.check_notice
    matched = check(change, [{"id": n["id"], "submitted_at": n["submitted_at"],
                               "effective_at": n["effective_at"], old_key: n["old"], new_key: n["new"]}
                              for n in notices if n["status"] != "REJECTED"])
    if "notice" in matched:
        row = next(n for n in notices if n["id"] == matched["notice"]["id"])
        kind = matched["result"]
        row["status"] = "APPROVED" if kind == "OK" else "SUSPICIOUS"
        row["recommendation"] = N.recommend(kind, matched)
    return matched


def _catalog() -> tuple[list[tuple], dict[str, str], dict[str, list[str]], list[dict], dict[str, dict]]:
    """Товары (кортежи как раньше), фото, у кого что продаётся, магазины, метаданные товаров."""
    ai_units = _ai_units()
    raw = build_products(random.Random(f"{SEED}:catalog"))
    rng = random.Random(f"{SEED}:listing")
    products, images, listing, meta = [], {}, {}, {}
    for p in raw:
        meta[p["id"]] = {"category": p["category"], "brand": p["brand"], "base": p["base"],
                         "quality_score": p["quality_score"]}
        name, _, pack = p["title"].rpartition(", ")
        food = p["category"] == "food"
        unit, qty = _unit_qty(pack) if food else ("dona", 1)                       # цена за кг/л — только для еды
        choice = ai_units.get(p["base"])
        if choice:                                                                  # решение AI (проверено в ml/units.py)
            unit, qty = _apply_unit(choice, unit, qty, food)
        elif food and p["base"] in PIECE_BASES:                                    # запасное правило: хлеб и яйца — штуками
            unit, qty = "dona", (qty if unit == "dona" else 1)
        products.append((p["id"], name, pack, unit, qty, p["ref_price"], p["subcategory"]))
        images[p["id"]] = image_slug(p["base"])
        eligible = [s["id"] for s in _STORES if p["category"] in s["sells"]]
        listing[p["id"]] = sorted(rng.sample(eligible, rng.randint(3, min(10, len(eligible)))))
        if p["id"] == HERO_ID:                                  # демо-товару нужно ≥ 5 магазинов (три сценария в одном товаре)
            listing[p["id"]] = sorted(random.Random(f"{SEED}:hero").sample(eligible, min(8, len(eligible))))
    stores = [{"id": s["id"], "name": s["name"], "factor": s["price_level"], "type": s["type"], "city": s["city"],
               "rating": s["rating"]} for s in _STORES]
    return products, images, listing, stores, meta


def _rating(pid: str, sid: str, quality: int, store_rating: float) -> float:
    """Оценка предложения 1–5: качество товара + репутация магазина + небольшой шум (отдельный генератор случайных чисел)."""
    rng = random.Random(f"{SEED}:rating:{pid}:{sid}")
    return round(min(5.0, max(1.0, 2.8 + quality / 100 * 2 + rng.gauss(0, 0.15) + (store_rating - 4.2) * 0.3)), 1)


def _plan(listing: dict[str, list[str]]) -> tuple[dict, dict]:
    """Какой сценарий достаётся какому предложению. Один сценарий — один товар (без случайных совпадений)."""
    rng = random.Random(f"{SEED}:plan")
    order = sorted(listing)
    rng.shuffle(order)
    used: set[str] = set()

    def pick(n: int, min_offers: int = 3) -> list[str]:
        out = []
        for pid in order:
            if pid in used or len(listing[pid]) < min_offers:
                continue
            used.add(pid)
            out.append(pid)
            if len(out) == n:
                break
        return out

    plan: dict[tuple[str, str], dict] = {}
    meta: dict[str, list] = {"fake": [], "honest": [], "notice_ok": [], "too_late": [], "no_notice": [],
                             "sync": [], "outlier": [], "gouging": [], "pending": []}
    level = {s["id"]: s["price_level"] for s in _STORES}

    def one(pid):
        return rng.choice(listing[pid])

    # Демо-товар сайта покупателя (p0035): в одном товаре три сценария в разных магазинах — фейковая и честная
    # скидка, завышенная цена. Один рост цены (фейк) — не картель (нужно 3 магазина), поэтому сигналы не смешиваются.
    if HERO_ID in listing and len(listing[HERO_ID]) >= 5:
        used.add(HERO_ID)
        s_fake, s_honest, s_gouge = listing[HERO_ID][1], listing[HERO_ID][2], listing[HERO_ID][3]
        plan[(HERO_ID, s_fake)] = {"fake": True, "steps": [(50, rng.uniform(1.25, 1.40))]}
        meta["fake"].append((HERO_ID, s_fake))
        plan[(HERO_ID, s_honest)] = {"honest": True}
        meta["honest"].append((HERO_ID, s_honest))
        plan[(HERO_ID, s_gouge)] = {"const": rng.uniform(1.32, 1.36) / level[s_gouge]}
        meta["gouging"].append((HERO_ID, s_gouge))
    for pid in pick(N_FAKE):
        sid = one(pid)
        plan[(pid, sid)] = {"fake": True, "steps": [(50, rng.uniform(1.25, 1.40))]}
        meta["fake"].append((pid, sid))
    for pid in pick(N_HONEST):
        sid = one(pid)
        plan[(pid, sid)] = {"honest": True}
        meta["honest"].append((pid, sid))
    for name, n, lo, hi, mlo, mhi in (("notice_ok", N_NOTICE_OK, 42, 58, 1.06, 1.09),
                                      ("too_late", N_TOO_LATE, 50, 58, 1.06, 1.09),
                                      ("no_notice", N_NO_NOTICE, 45, 59, 1.07, 1.12)):
        for pid in pick(n):
            sid, s = one(pid), rng.randint(lo, hi)
            lead = {"notice_ok": rng.choice([48, 60]), "too_late": rng.choice([12, 24, 36])}.get(name)
            plan[(pid, sid)] = {"steps": [(s, rng.uniform(mlo, mhi))], "notice_step": s, "lead": lead}
            meta[name].append((pid, sid))
    for pid in pick(N_SYNC, min_offers=4):
        s = rng.randint(50, 58)
        for sid, at in zip(rng.sample(listing[pid], 3), (s, s, s + 1)):
            plan[(pid, sid)] = {"steps": [(at, rng.uniform(1.07, 1.10))]}
            meta["sync"].append((pid, sid))
    for pid in pick(N_OUTLIER, min_offers=5):
        sid = one(pid)
        plan[(pid, sid)] = {"const": rng.uniform(1.7, 2.1)}
        meta["outlier"].append((pid, sid))
    for pid in pick(N_GOUGING, min_offers=4):                 # цена +32–42% к базовой, независимо от «уровня» магазина
        sid = one(pid)
        plan[(pid, sid)] = {"const": rng.uniform(1.32, 1.42) / level[sid]}
        meta["gouging"].append((pid, sid))
    for pid in pick(N_PENDING):
        sid = one(pid)
        plan[(pid, sid)] = {"pending": rng.choice([(17, 31), (5, 43)])}
        meta["pending"].append((pid, sid))
    return plan, meta


def _walk(rng: random.Random, store_type: str) -> tuple[list[int], list[int] | None]:
    """Обычная динамика остатка и «в корзинах» за 72 ч: остаток убывает и пополняется, корзины колеблются."""
    stock = rng.randint(5, 60) if store_type in ("marketplace", "electronics") else (
        rng.randint(30, 400) if store_type == "supermarket" else rng.randint(20, 300))
    carts = rng.randint(5, 90) if store_type in ("marketplace", "electronics") else None
    s_out, c_out = [], []
    for _ in range(COUNTER_POINTS):
        s_out.append(stock)
        stock = max(1, stock - rng.randint(0, 3))
        if stock <= 3 and rng.random() < 0.5:
            stock += rng.randint(20, 60)
        if carts is not None:
            c_out.append(carts)
            carts = max(0, carts + rng.randint(-6, 6))
    return s_out, (c_out if carts is not None else None)


def _commerce(offers: dict, stores: dict, product_meta: dict) -> dict[str, list]:
    """Рассрочка и счётчики «осталось N» / «в корзинах» у каждого предложения + сценарии слоёв E и F.

    Честные предложения: рассрочка без наценки; неизменный, но БОЛЬШОЙ остаток (обычный склад — не давление).
    """
    rng = random.Random(f"{SEED}:commerce")
    for o in offers.values():                                    # базовая динамика для всех
        s, c = _walk(rng, stores[o["store_id"]]["type"])
        o.update(installment=None, stock_left=s[-1], in_carts=c[-1] if c else None,
                 counters={"stock": s, "carts": c, "step_hours": COUNTER_STEP_H})
    keys = sorted(offers)
    rng.shuffle(keys)
    sell_online = lambda k: stores[offers[k]["store_id"]]["type"] in ("marketplace", "electronics")  # noqa: E731
    inst_pool = [k for k in keys if sell_online(k) and product_meta[offers[k]["product_id"]]["category"] == "electronics"
                 and offers[k]["prices"][-1] >= 300_000]
    meta: dict[str, list] = {"installment_bad": [], "installment_ok": [], "scarcity": [], "stock_ok": []}
    for i, k in enumerate(inst_pool[:N_INSTALL_BAD + N_INSTALL_OK]):
        o, months = offers[k], rng.choice([3, 6, 12])
        price = o["prices"][-1]
        bad = i < N_INSTALL_BAD
        total = price * (rng.uniform(1.08, 1.25) if bad else 1.0)
        o["installment"] = {"monthly": int(round(total / months)) if bad else -(-price // months), "months": months}
        meta["installment_bad" if bad else "installment_ok"].append(tuple(k.split("|")))
    used = set(inst_pool[:N_INSTALL_BAD + N_INSTALL_OK])
    scar_pool = [k for k in keys if sell_online(k) and k not in used]
    for i, k in enumerate(scar_pool[:N_SCARCITY + N_STOCK_OK]):
        o, urgent = offers[k], i < N_SCARCITY
        stock = rng.randint(2, 9) if urgent else rng.randint(60, 200)
        carts = rng.randint(20, 120)
        o.update(stock_left=stock, in_carts=carts,
                 counters={"stock": [stock] * COUNTER_POINTS, "carts": [carts] * COUNTER_POINTS,
                           "step_hours": COUNTER_STEP_H})
        meta["scarcity" if urgent else "stock_ok"].append(tuple(k.split("|")))
    return meta


def build() -> dict:
    products_list, images, listing, store_list, product_meta = _catalog()
    stores = {s["id"]: s for s in store_list}
    products = {p[0]: p for p in products_list}
    plan, meta = _plan(listing)

    offers: dict[str, dict] = {}
    for pid, name, pack, unit, qty, base, cat in products_list:
        for sid in listing[pid]:
            o = _offer(pid, sid, base, stores[sid]["factor"], plan.get((pid, sid), {}))
            o.update(product_id=pid, store_id=sid,
                     rating=_rating(pid, sid, product_meta[pid]["quality_score"], stores[sid]["rating"]))
            offers[f"{pid}|{sid}"] = o
    meta.update(_commerce(offers, stores, product_meta))

    notices: list[dict] = []

    def add(**kw):
        notices.append(_notice(f"n_{len(notices) + 1}", **kw))

    cur = lambda pid, sid: offers[f"{pid}|{sid}"]["prices"][-1]  # noqa: E731
    for (pid, sid), p in plan.items():
        if p.get("lead"):                                                    # уведомление к росту цены
            s, prices = p["notice_step"], offers[f"{pid}|{sid}"]["prices"]
            add(kind="PRICE", store=stores[sid], product=products[pid], old=prices[s - 1], new=prices[s],
                reason="Yetkazib beruvchi narxi oshdi", submitted=_ts(s) - timedelta(hours=p["lead"]),
                effective=_ts(s), status="PENDING", unit="so'm")
    for (pid, sid), p in plan.items():
        if p.get("pending"):                                                 # будущее повышение
            ago, ahead = p["pending"]
            add(kind="PRICE", store=stores[sid], product=products[pid], old=cur(pid, sid),
                new=_r100(cur(pid, sid) * 1.08), reason="Mavsumiy talab",
                submitted=DEMO_NOW - timedelta(hours=ago), effective=DEMO_NOW + timedelta(hours=ahead),
                status="PENDING", unit="so'm")

    # Комиссия маркетплейсов (первые четыре магазина — маркетплейсы)
    marketplaces = [{"id": s["id"], "name": s["name"]} for s in _STORES if s["type"] == "marketplace"]
    m1, m2, m3, m4 = marketplaces
    commission_history = {
        m1["id"]: [{"at": _iso(T0), "rate": 10.0}, {"at": _iso(_ts(40)), "rate": 11.0}],   # с уведомлением вовремя
        m2["id"]: [{"at": _iso(T0), "rate": 8.0}, {"at": _iso(_ts(54)), "rate": 11.0}],    # без уведомления
        m3["id"]: [{"at": _iso(T0), "rate": 9.0}, {"at": _iso(_ts(50)), "rate": 12.0}],    # уведомление поздно
        m4["id"]: [{"at": _iso(T0), "rate": 12.0}],
    }
    add(kind="COMMISSION", store=m1, product=None, old=10.0, new=11.0, reason="Logistika xarajatlari",
        submitted=_ts(30), effective=_ts(40), status="PENDING", unit="%")
    add(kind="COMMISSION", store=m3, product=None, old=9.0, new=12.0, reason="Platforma xizmatlari kengaytirildi",
        submitted=_ts(48), effective=_ts(50), status="PENDING", unit="%")
    add(kind="COMMISSION", store=m1, product=None, old=11.0, new=14.0, reason="Platforma xizmatlari kengaytirildi",
        submitted=DEMO_NOW - timedelta(hours=1), effective=DEMO_NOW + timedelta(hours=47), status="PENDING", unit="%")

    violations: list[dict] = []

    def viol(kind, severity, store_id, product_id, text, evidence, rec_kind, rec_detail=None):
        violations.append({"id": f"v_{len(violations) + 1}", "kind": kind, "severity": severity,
                           "store_id": store_id, "store_name": (stores.get(store_id) or {"name": store_id})["name"],
                           "product_id": product_id, "product_name": products[product_id][1] if product_id else None,
                           "summary_uz": text, "evidence": evidence,
                           "recommendation": N.recommend(rec_kind, rec_detail), "source": "demo"})

    notices_by_offer: dict[tuple, list[dict]] = {}
    for n in notices:
        if n["kind"] == "PRICE":
            notices_by_offer.setdefault((n["product_id"], n["store_id"]), []).append(n)

    inc_by_product: dict[str, list[dict]] = {}
    for key, o in offers.items():
        pid, sid = key.split("|")
        series = [{"ts": _ts(i), "price": p} for i, p in enumerate(o["prices"])]
        mine = notices_by_offer.get((pid, sid), [])
        for inc in N.detect_increases(series):
            inc_by_product.setdefault(pid, []).append({"store": sid, "at": inc["at"], "pct": inc["pct"]})
            res = _match_notice(inc, mine)
            label = f"{stores[sid]['name']}: {products[pid][1]} narxi {inc['pct']}% oshgan"
            ev = {"old_price": inc["old"], "new_price": inc["new"], "increase_pct": inc["pct"],
                  "observed_at": _iso(inc["at"]), "previous_observed_at": _iso(inc["previous_at"]),
                  "rule_basis": "PROPOSED_48H"}
            if res["result"] == "NO_NOTICE":
                viol("NO_NOTICE_INCREASE", "FACT", sid, pid, label + ", mos xabarnoma topilmadi.", ev, "NO_NOTICE")
            elif res["result"] == "TOO_LATE":
                n = res["notice"]
                viol("NOTICE_TOO_LATE", "FACT", sid, pid,
                     label + f", xabarnoma {res['lead_hours']:g} soat oldin berilgan.",
                     {**ev, "lead_hours": res["lead_hours"], "notice_id": n["id"],
                      "effective_at": n["effective_at"]}, "TOO_LATE", res)
        r = next((r for r in o["verdict"]["reasons"]
                  if r["severity"] == "FACT" and r["code"] == "OLD_ABOVE_PRE_DISCOUNT_MIN"), None)
        if r is not None:
            viol("FAKE_DISCOUNT", "FACT", sid, pid,
                 f"{stores[sid]['name']}: {products[pid][1]} uchun chizilgan narx oxirgi 30 kundagi eng past narxdan baland.",
                 r["evidence"], "FAKE_DISCOUNT")
    for pid, incs in inc_by_product.items():
        for g in N.detect_sync_increases(incs):
            viol("SYNC_INCREASE", "SIGNAL", None, pid,
                 f"{products[pid][1]}: {len(g['stores'])} ta do'kon {g['pct_min']}–{g['pct_max']}% oshirgan, 24 soat ichida.",
                 {"stores": g["stores"], "from": _iso(g["from"]), "to": _iso(g["to"]),
                  "pct_min": g["pct_min"], "pct_max": g["pct_max"]}, "SYNC")
    for pid in products:
        cur_prices = {k.split("|")[1]: o["prices"][-1] for k, o in offers.items() if k.startswith(pid + "|")}
        for out in N.detect_outliers(cur_prices):
            viol("PRICE_ANOMALY", "SIGNAL", out["store"], pid,
                 f"{stores[out['store']]['name']}: {products[pid][1]} narxi medianadan {out['deviation_pct']}% farq qiladi.",
                 out, "OUTLIER")
    for pid in products:
        cur_prices = {k.split("|")[1]: o["prices"][-1] for k, o in offers.items() if k.startswith(pid + "|")}
        for out in N.detect_overpriced(cur_prices):
            viol("PRICE_GOUGING", "SIGNAL", out["store"], pid,
                 f"{stores[out['store']]['name']}: {products[pid][1]} narxi boshqa do'konlar medianasidan "
                 f"{out['deviation_pct']}% baland va hammadan qimmat.", out, "GOUGING")
    for key, o in offers.items():                       # слои E и F: рассрочка и «замёрзший» остаток
        pid, sid = key.split("|")
        if o["installment"]:
            ev = N.detect_installment_markup(o["prices"][-1], o["installment"]["monthly"], o["installment"]["months"])
            if ev:
                viol("INSTALLMENT_MARKUP", "SIGNAL", sid, pid,
                     f"{stores[sid]['name']}: {products[pid][1]} uchun {ev['months']} oy × {int(ev['monthly']):,} "
                     f"so'm — narxdan {ev['overpay_pct']}% qimmat.".replace(",", " "), ev, "INSTALLMENT")
        c = o["counters"]
        ev = N.detect_frozen_counters(c["stock"], c["carts"], c["step_hours"])
        if ev:
            viol("FAKE_SCARCITY", "SIGNAL", sid, pid,
                 f"{stores[sid]['name']}: {products[pid][1]} uchun «{ev['stock']} dona qoldi» yozuvi "
                 f"{ev['hours']} soat o'zgarmagan.", ev, "SCARCITY")
    for sid, hist in commission_history.items():
        for a, b in zip(hist, hist[1:]):
            if b["rate"] <= a["rate"]:
                continue
            ch = {"at": b["at"], "previous_at": a["at"], "old": a["rate"], "new": b["rate"]}
            mine = [n for n in notices if n["kind"] == "COMMISSION" and n["store_id"] == sid]
            res = _match_notice(ch, mine, commission=True)
            if res["result"] == "NO_NOTICE":
                viol("NO_NOTICE_COMMISSION", "FACT", sid, None,
                     f"{stores[sid]['name']}: komissiya {a['rate']}% dan {b['rate']}% ga oshgan, mos xabarnoma topilmadi.",
                     {"old": a["rate"], "new": b["rate"], "at": b["at"],
                      "previous_observed_at": a["at"], "rule_basis": "PROPOSED_48H"},
                     "NO_NOTICE", {"kind": "COMMISSION"})
            elif res["result"] == "TOO_LATE":
                n = res["notice"]
                viol("NOTICE_TOO_LATE", "FACT", sid, None,
                     f"{stores[sid]['name']}: komissiya {a['rate']}% dan {b['rate']}% ga oshgan, xabarnoma {res['lead_hours']:g} soat oldin berilgan.",
                     {"old": a["rate"], "new": b["rate"], "at": b["at"],
                      "previous_observed_at": a["at"], "lead_hours": res["lead_hours"],
                      "notice_id": n["id"], "effective_at": n["effective_at"],
                      "rule_basis": "PROPOSED_48H"},
                     "TOO_LATE", res)
    for n in notices:
        if "recommendation" not in n:
            if n["kind"] == "COMMISSION" and N.commission_jump(n["old"], n["new"]):
                n["recommendation"] = N.recommend("COMMISSION_JUMP")
            else:
                n["recommendation"] = N.recommend("PENDING")

    flagged = {(v["product_id"], v["store_id"]) for v in violations if v["store_id"] and v["product_id"]}
    for v in violations:
        if v["kind"] == "SYNC_INCREASE":
            flagged |= {(v["product_id"], s) for s in v["evidence"]["stores"]}
    total = len(offers)
    clean = total - len({(k.split("|")[0], k.split("|")[1]) for k in offers} & flagged)
    index = {"score": round(100 * clean / total, 1), "offers": total, "clean_offers": clean,
             "formula": "100 × (buzilishsiz takliflar) / (barcha takliflar). Demo ma'lumot bo'yicha."}

    # kinds=[] — честные предложения (скидка по правилу, уведомление вовремя): нарушений быть не должно
    truth_kind = {"fake": ["FAKE_DISCOUNT", "NO_NOTICE_INCREASE"], "no_notice": ["NO_NOTICE_INCREASE"],
                  "too_late": ["NOTICE_TOO_LATE"], "sync": ["NO_NOTICE_INCREASE", "SYNC_INCREASE"],
                  "outlier": ["PRICE_ANOMALY"], "gouging": ["PRICE_GOUGING"],
                  "installment_bad": ["INSTALLMENT_MARKUP"], "scarcity": ["FAKE_SCARCITY"],
                  "installment_ok": [], "stock_ok": [],     # честная рассрочка и неизменный большой остаток — не нарушения
                  "honest": [], "notice_ok": [], "pending": []}
    ground_truth = [{"product_id": pid, "store_id": sid, "scenario": sc, "kinds": kinds}
                    for sc, kinds in truth_kind.items() for pid, sid in meta[sc]]
    ground_truth.append({"product_id": None, "store_id": m2["id"], "scenario": "commission_no_notice",
                         "kinds": ["NO_NOTICE_COMMISSION"]})
    ground_truth.append({"product_id": None, "store_id": m3["id"], "scenario": "commission_too_late",
                         "kinds": ["NOTICE_TOO_LATE"]})
    return {"source": "demo", "now": _iso(DEMO_NOW), "history_days": 30, "stores": store_list,
            "marketplaces": marketplaces, "products": products_list, "images": images,
            "product_meta": product_meta, "offers": offers,
            "notices": notices, "violations": violations, "commission_history": commission_history,
            "index": index, "ground_truth": ground_truth}


if __name__ == "__main__":
    d = build()
    from collections import Counter
    print(json.dumps({"products": len(d["products"]), "stores": len(d["stores"]), "offers": len(d["offers"]),
                      "notices": len(d["notices"]), "violations": dict(Counter(v["kind"] for v in d["violations"])),
                      "index": d["index"]["score"]}, ensure_ascii=False, indent=1))
