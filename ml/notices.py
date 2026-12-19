"""Правило «48 часов»: уведомления о повышении цены/комиссии, синхронные скачки, выбросы.

Чистые функции без БД и сети. Правило 48 часов — ПРЕДЛОЖЕНИЕ для Комитета, не действующая норма.
Принцип fail-closed: нет данных для вывода — не обвиняем.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from bisect import bisect_right
from math import floor, isfinite
from statistics import median

NOTICE_MIN_HOURS = 48        # срок по предложенному правилу, не действующая норма
INCREASE_MIN_PCT = 5.0       # с какого роста цены считаем «повышением»
NOTICE_PRICE_TOLERANCE = 0.03  # заявленная новая цена совпадает с фактической в пределах 3%
SYNC_WINDOW_HOURS = 24
SYNC_MIN_STORES = 3
COMMISSION_JUMP_PP = 3.0     # скачок комиссии в п.п., требующий проверки
COMMISSION_TOLERANCE_PP = 0.5
OUTLIER_MIN_DEV_PCT = 50.0
OUTLIER_MAD_K = 5.0
OVERPRICED_MIN_DEV_PCT = 25.0   # «высокая цена»: от +25% к медиане остальных, но ниже порога выброса (+50%)
OVERPRICED_ABOVE_ALL_PCT = 10.0  # и выше самой дорогой из остальных не менее чем на 10%
INSTALLMENT_TOLERANCE = 0.01     # платёж × месяцы может превышать цену на 1% (округление), больше — наценка
FROZEN_MIN_POINTS = 10           # «замёрзший» счётчик: не менее 10 замеров ...
FROZEN_MIN_HOURS = 24            # ... за 24 часа и дольше
FROZEN_URGENT_STOCK = 10         # ... и только если остаток «давит» на покупателя («осталось ≤ 10»)


def _utc(value: datetime | str) -> datetime:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _valid_number(value: object, *, allow_zero: bool = False) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value) and (value >= 0 if allow_zero else value > 0)
    except OverflowError:
        return False


def _timestamp(value: object) -> datetime | None:
    try:
        return _utc(value) if isinstance(value, (datetime, str)) else None
    except (TypeError, ValueError, OverflowError):
        return None


def detect_increases(series: list[dict], min_pct: float | None = None) -> list[dict]:
    """Находим повышения только между последовательными, однозначными снимками."""
    min_pct = INCREASE_MIN_PCT if min_pct is None else min_pct
    times = [_timestamp(row.get("ts")) for row in series]
    duplicates = set()
    seen = set()
    for time in times:
        if time in seen:
            duplicates.add(time)
        seen.add(time)
    out = []
    for i, (a, b) in enumerate(zip(series, series[1:])):
        prev, at = times[i:i + 2]
        old, new = a.get("price"), b.get("price")
        if prev is None or at is None or prev >= at or prev in duplicates or at in duplicates:
            continue
        if not _valid_number(old) or not _valid_number(new) or new <= old:
            continue
        pct = (new - old) / old * 100
        if pct >= min_pct:
            out.append({"at": at, "previous_at": prev, "old": old, "new": new, "pct": round(pct, 1)})
    return out


def _check_notice(change: dict, notices: list[dict], min_hours: int, *, commission: bool) -> dict:
    """Сопоставляем суммы и окно события; время уведомления сверяем с началом."""
    at = _timestamp(change.get("at"))
    prev = _timestamp(change.get("previous_at"))
    old, new = change.get("old"), change.get("new")
    if (at is None or ("previous_at" in change and (prev is None or prev >= at))
            or not _valid_number(old, allow_zero=commission) or not _valid_number(new)):
        return {"result": "INSUFFICIENT"}
    if (commission and (old > 100 or new > 100)) or new <= old:
        return {"result": "INSUFFICIENT"}

    def near(stated, actual):
        tolerance = COMMISSION_TOLERANCE_PP if commission else actual * NOTICE_PRICE_TOLERANCE
        return abs(stated - actual) <= tolerance

    candidates = []
    uncertain = False
    new_key, old_key = ("new_rate", "old_rate") if commission else ("new_price", "old_price")
    for row in notices:
        stated, stated_old = row.get(new_key), row.get(old_key)
        submitted, effective = _timestamp(row.get("submitted_at")), _timestamp(row.get("effective_at"))
        if effective is not None and (effective > at or (effective <= prev if prev is not None else effective != at)):
            continue
        if _valid_number(stated) and not near(stated, new):
            continue
        if _valid_number(stated_old, allow_zero=commission) and not near(stated_old, old):
            continue
        strict = prev is not None or "effective_at" in row
        if (not _valid_number(stated) or submitted is None
                or (strict and (effective is None or not _valid_number(stated_old, allow_zero=commission)))):
            uncertain = True
            continue
        if _valid_number(stated_old, allow_zero=commission) and stated <= stated_old:
            uncertain = True
            continue
        effective = effective or at  # Совместимость со старыми вызовами без окна снимков.
        if submitted > effective:
            continue
        candidates.append((effective, submitted, row))
    if uncertain:
        return {"result": "INSUFFICIENT"}
    if not candidates:
        return {"result": "NO_NOTICE"}
    if len({e for e, _, _ in candidates}) > 1:
        return {"result": "INSUFFICIENT"}
    effective, submitted, best = min(candidates, key=lambda x: (x[1], str(x[2].get("id", ""))))
    lead = (effective - submitted) / timedelta(hours=1)
    if lead < min_hours:
        return {"result": "TOO_LATE", "lead_hours": floor(lead * 10) / 10, "notice": best}
    return {"result": "OK", "lead_hours": round(lead, 1), "notice": best}


def check_notice(increase: dict, notices: list[dict], min_hours: int | None = None) -> dict:
    """Проверка уведомления о цене для одного магазина и товара."""
    min_hours = NOTICE_MIN_HOURS if min_hours is None else min_hours
    return _check_notice(increase, notices, min_hours, commission=False)


def detect_sync_increases(increases: list[dict], window_hours: int | None = None,
                          min_stores: int | None = None) -> list[dict]:
    """Ищем отдельные окна подтверждённых повышений; это сигнал, не обвинение."""
    window_hours = SYNC_WINDOW_HOURS if window_hours is None else window_hours
    min_stores = SYNC_MIN_STORES if min_stores is None else min_stores
    items = []
    for event in increases:
        at, store, pct = _timestamp(event.get("at")), event.get("store"), event.get("pct")
        if at is not None and isinstance(store, str) and store.strip() and _valid_number(pct):
            items.append((at, store, pct))
    items.sort()
    times = [item[0] for item in items]
    groups, last_right = [], 0
    end_by_stores: dict[tuple[str, ...], int] = {}
    for i, start in enumerate(times):
        right = bisect_right(times, start + timedelta(hours=window_hours))
        if right <= last_right:
            continue  # Это окно целиком входит в уже показанное окно.
        grp = items[i:right]
        stores = sorted({store for _, store, _ in grp})
        key = tuple(stores)
        if len(stores) >= min_stores and i >= end_by_stores.get(key, 0):
            end_by_stores[key] = right
            pcts = [pct for _, _, pct in grp]
            groups.append({"stores": stores, "from": start, "to": grp[-1][0],
                           "pct_min": min(pcts), "pct_max": max(pcts)})
            last_right = right
    return groups


def check_commission(change: dict, notices: list[dict], min_hours: int | None = None) -> dict:
    min_hours = NOTICE_MIN_HOURS if min_hours is None else min_hours
    return _check_notice(change, notices, min_hours, commission=True)


def commission_jump(old: float, new: float) -> bool:
    return (_valid_number(old, allow_zero=True) and _valid_number(new)
            and new <= 100 and new - old >= COMMISSION_JUMP_PP)


def detect_outliers(prices: dict[str, int]) -> list[dict]:
    """Медиана/MAD; без достаточной опоры не публикуем сигнал."""
    valid = {key: value for key, value in prices.items()
             if isinstance(key, str) and key.strip() and _valid_number(value)}
    if len(valid) < 4:
        return []
    vals = list(valid.values())
    med = median(vals)
    mad = median(abs(v - med) for v in vals)
    if mad == 0 and vals.count(med) < 3:
        return []
    scale = 1.4826 * mad
    out = []
    for store, price in valid.items():
        delta = abs(price - med)
        dev = delta / med * 100
        if dev >= OUTLIER_MIN_DEV_PCT and (not scale or delta / scale >= OUTLIER_MAD_K):
            out.append({"store": store, "price": price, "median": med, "deviation_pct": round(dev, 1)})
    return out


def detect_overpriced(prices: dict[str, int]) -> list[dict]:
    """Высокая цена: магазин заметно дороже остальных, но это ещё не выброс (+50% и выше — detect_outliers).

    Цену магазина сравниваем с медианой ДРУГИХ магазинов (иначе сам завышенный магазин тянет медиану вверх),
    и требуем, чтобы он был дороже всех остальных. Два дорогих магазина сразу не обвиняем: это не «одиночное
    завышение». Сигнал, не обвинение; нужно не менее четырёх сопоставимых положительных цен.
    """
    valid = {key: value for key, value in prices.items()
             if isinstance(key, str) and key.strip() and _valid_number(value)}
    if len(valid) < 4:
        return []
    out = []
    for store, price in valid.items():
        others = [v for k, v in valid.items() if k != store]
        med = median(others)
        dev = (price - med) / med * 100
        if (OVERPRICED_MIN_DEV_PCT <= dev < OUTLIER_MIN_DEV_PCT
                and price >= max(others) * (1 + OVERPRICED_ABOVE_ALL_PCT / 100)):
            out.append({"store": store, "price": price, "median": med, "deviation_pct": round(dev, 1)})
    return out


def detect_installment_markup(price: float, monthly: float, months: int) -> dict | None:
    """Рассрочка «без процентов»: если платёж × месяцы заметно больше цены — скрытая наценка (слой E).

    Это сигнал: наценка законна, если указана явно (ПП-294), поэтому инспектор проверяет, раскрыта ли она.
    """
    if (not _valid_number(price) or not _valid_number(monthly) or type(months) is not int or months <= 0):
        return None
    total = monthly * months
    if total <= price * (1 + INSTALLMENT_TOLERANCE):
        return None
    over = total - price
    return {"price": price, "monthly": monthly, "months": months, "total": total,
            "overpay": over, "overpay_pct": round(over / price * 100, 1)}


def detect_frozen_counters(stock: list, carts: list | None, step_hours: float,
                           urgent_stock: int | None = None) -> dict | None:
    """Фейковый дефицит (слой F): «осталось N» (и «N в корзинах») не меняется сутки и дольше.

    Сигналим, только если остаток «давит» (≤ urgent_stock): неизменный большой остаток — обычный склад, не давление.
    """
    urgent_stock = FROZEN_URGENT_STOCK if urgent_stock is None else urgent_stock
    pts = [s for s in stock if _valid_number(s, allow_zero=True)]
    if len(pts) < FROZEN_MIN_POINTS or len(pts) != len(stock):
        return None
    hours = (len(pts) - 1) * step_hours
    if hours < FROZEN_MIN_HOURS or len(set(pts)) != 1 or pts[0] <= 0 or pts[0] > urgent_stock:
        return None
    cart_pts = [c for c in carts if _valid_number(c, allow_zero=False)] if carts else []
    carts_frozen = bool(carts) and len(cart_pts) == len(pts) and len(set(cart_pts)) == 1
    return {"stock": pts[0], "carts": cart_pts[0] if carts_frozen else None, "hours": round(hours),
            "points": len(pts), "carts_frozen": carts_frozen}


def recommend(kind: str, detail: dict | None = None) -> dict[str, str]:
    """Рекомендация инспектору по правилам (не решение): approve / review / reject."""
    d = detail or {}
    if kind == "OK" and _valid_number(d.get("lead_hours"), allow_zero=True):
        return {"action": "approve", "text": f"Xabarnoma {d['lead_hours']:g} soat oldin berilgan. Bu taklif etilgan 48 soatlik mezonga mos."}
    if kind == "NO_NOTICE":
        subject = "Komissiya" if d.get("kind") == "COMMISSION" else "Narx"
        return {"action": "review", "text": f"{subject} oshishi uchun mos xabarnoma topilmadi. Taklif etilgan 48 soatlik mezon bo‘yicha hujjatlarni tekshiring."}
    if kind == "TOO_LATE" and _valid_number(d.get("lead_hours"), allow_zero=True):
        return {"action": "review", "text": f"Xabarnoma {d['lead_hours']:g} soat oldin berilgan. Bu taklif etilgan 48 soatlik mezondan kam."}
    if kind == "INSUFFICIENT":
        return {"action": "review", "text": "Xulosa uchun ma’lumot yetarli emas. Avval narxlar va sanalarni tekshiring."}
    if kind == "SYNC":
        return {"action": "review", "text": "Bir necha do'konda narx 24 soat ichida oshgan. Bu kelishuv isboti emas; umumiy xarajatlar kabi sabablarni tekshiring."}
    if kind == "OUTLIER":
        return {"action": "review", "text": "Narx boshqa do'konlar medianidan keskin farq qiladi. Sabab so'rash tavsiya etiladi."}
    if kind == "INSTALLMENT":
        return {"action": "review", "text": "Muddatli to'lov jami narxdan yuqori. Ustama xaridorga aniq va oldindan ko'rsatilganini tekshiring (\"foizsiz\" deb reklama qilinmaganmi)."}
    if kind == "SCARCITY":
        return {"action": "review", "text": "\"Oz qoldi\" yozuvi bir necha kun o'zgarmagan: sun'iy tanqislik bo'lishi mumkin. Ombor ma'lumotini so'rash tavsiya etiladi."}
    if kind == "GOUGING":
        return {"action": "review", "text": "Narx boshqa do'konlardagi medianadan sezilarli baland va eng qimmat taklif. Narx asosini (xarajat, komissiya, yetkazib berish) so'rash tavsiya etiladi."}
    if kind == "FAKE_DISCOUNT":
        return {"action": "reject", "text": "Chizilgan narx chegirmadan oldingi 30 kunda qayd etilgan eng past narxdan baland. Dalillarni inspektor tekshiradi."}
    if kind == "PENDING":
        return {"action": "review", "text": "Xabarnoma qabul qilindi. Oshirish sababi va boshlanish vaqtini tekshiring."}
    if kind == "COMMISSION_JUMP":
        return {"action": "review", "text": "Komissiya bir martada keskin oshmoqda. Narxga ta'siri mumkin: sababini so'rash tavsiya etiladi."}
    return {"action": "review", "text": "Qo'shimcha tekshiruv kerak."}
