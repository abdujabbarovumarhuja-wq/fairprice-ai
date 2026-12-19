"""FairPrice AI — механизм детекции.

Чистые функции без БД: на вход данные о товаре, на выход вердикт по контракту API.
Слои:
  A — факты по правилу 30 дней: арифметика и история строго до начала скидки -> FACT
  B — сравнение с рынком (тот же товар у других)                           -> SIGNAL
  C — поведение продавца                                                   -> SIGNAL
  D — устойчивый скачок обычной цены вокруг начала скидки (PELT)          -> SIGNAL
  E — сумма известных платежей рассрочки и разница с обычной ценой (не полная стоимость при неполных условиях) -> INFO
  F — фейковый дефицит (счётчики не меняются)                              -> SIGNAL
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any

DAYS_REQUIRED = 30
MAX_HISTORY_GAP_HOURS = 24   # допустимый разрыв между снимками для подтверждения непрерывности окна
PCT_TOLERANCE = 2.0          # п.п. расхождения показанного % и расчётного
MARKET_MAX_MARGIN = 1.05     # старая цена выше максимума рынка более чем на 5%
MARKET_MEDIAN_RATIO = 1.30   # старая цена выше медианы рынка более чем в 1,3 раза
INSTALLMENT_TOLERANCE = 0.01 # 1% на округления
INSTALLMENT_REQUIRED_TERMS = ("down_payment", "fees", "contract_terms", "zero_pct_claimed")
SEVERITY_ORDER = {"FACT": 0, "SIGNAL": 1, "INFO": 2}
SELLER_DISCOUNT_SHARE = 0.80
SELLER_MIN_PRODUCTS = 10
FROZEN_MIN_SNAPSHOTS = 10
FROZEN_MIN_HOURS = 24


def fmt(n: float | int | None) -> str:
    """12399000 -> '12 399 000'."""
    if n is None:
        return "—"
    return f"{int(round(n)):,}".replace(",", " ")


@dataclass
class Reason:
    layer: str
    code: str
    severity: str  # FACT | SIGNAL | INFO
    text: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"layer": self.layer, "code": self.code, "severity": self.severity,
                "text": self.text, "evidence": self.evidence}


def _parse_ts(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def _ts(s: dict) -> datetime:
    return _parse_ts(s["ts"])


def _has_tz(dts: list[datetime]) -> bool:
    return any(dt.tzinfo is not None and dt.utcoffset() is not None for dt in dts)


def _to_comparable_ts(dt: datetime, use_utc: bool) -> datetime:
    if not use_utc:
        return dt
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _sort_snapshots(snapshots: list[dict]) -> list[dict]:
    use_utc = _has_tz([_ts(s) for s in snapshots])
    return sorted(snapshots, key=lambda s: _to_comparable_ts(_ts(s), use_utc))


def _span_seconds(first: datetime, last: datetime) -> float:
    use_utc = _has_tz([first, last])
    return (_to_comparable_ts(last, use_utc) - _to_comparable_ts(first, use_utc)).total_seconds()


def _norm_id(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _norm_terms(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        if not value:
            return None
        normalized: dict[str, Any] = {}
        for k in sorted(value.keys(), key=lambda key: str(key)):
            key_str = str(k).strip()
            if not key_str:
                return None
            val = value[k]
            if isinstance(val, str):
                val = val.strip()
                if not val:
                    return None
            elif val is None:
                return None
            normalized[key_str] = val
        return normalized
    return None


def _comparability_key(snapshot: dict) -> tuple[str, str, Any] | None:
    seller_id = _norm_id(snapshot.get("seller_id"))
    sku_id = _norm_id(snapshot.get("sku_id"))
    raw_terms = snapshot.get("terms") if "terms" in snapshot else snapshot.get("conditions")
    terms = _norm_terms(raw_terms)
    if seller_id is None or sku_id is None or terms is None:
        return None
    return (seller_id, sku_id, terms)


def _snapshot_id(snapshot: dict) -> str | None:
    raw = snapshot.get("snapshot_id") if snapshot.get("snapshot_id") is not None else snapshot.get("id")
    return _norm_id(raw)


def _snapshot_ref(snapshot: dict) -> str | None:
    for key in ("snapshot_ref", "url", "sha256"):
        val = _norm_id(snapshot.get(key))
        if val is not None:
            return val
    return None


def coverage_days(snapshots: list[dict]) -> float:
    if len(snapshots) < 2:
        return 0.0
    ordered = _sort_snapshots(snapshots)
    span_sec = _span_seconds(_ts(ordered[0]), _ts(ordered[-1]))
    return round(span_sec / 86400, 1)


# ---------------------------------------------------------------- слой A
def check_discount_arithmetic(snapshot: dict, shown_discount_pct: float | None) -> list[Reason]:
    """Проверка арифметики текущего снимка (не зависит от 30-дневной истории)."""
    reasons: list[Reason] = []
    price, old = snapshot.get("price"), snapshot.get("old_price")

    if (old is not None and not isinstance(old, bool) and old > 0
            and price is not None and not isinstance(price, bool) and price > 0):
        calc_pct = (old - price) / old * 100
        if price >= old:
            reasons.append(Reason("A", "NO_REAL_DISCOUNT", "FACT",
                f"Joriy narx ({fmt(price)} so'm) chizilgan narxdan ({fmt(old)} so'm) past emas — haqiqiy chegirma yo'q.",
                {"price": price, "old_price": old}))
        if shown_discount_pct is not None and abs(shown_discount_pct - calc_pct) > PCT_TOLERANCE:
            reasons.append(Reason("A", "PCT_MISMATCH", "FACT",
                f"Ko'rsatilgan chegirma {shown_discount_pct:.0f}%, hisob bo'yicha esa {calc_pct:.1f}%.",
                {"shown_pct": shown_discount_pct, "calculated_pct": round(calc_pct, 1)}))
    return reasons


def _evaluate_historical_30d(snapshots: list[dict],
                             discount_started_at: datetime | str | None = None,
                             discount_start_confirmed: bool | None = None,
                             history_complete_confirmed: bool | None = None) -> tuple[list[Reason], bool]:
    """Исторический FACT и флаг достаточности подтверждённой 30-дневной истории."""
    if not snapshots:
        return ([], False)
    ordered = _sort_snapshots(snapshots)
    last = ordered[-1]
    price, old = last.get("price"), last.get("old_price")
    if old is None or price is None or old <= price:
        return ([], False)

    # Дата начала скидки должна быть явно подтверждена (fail-closed: не выводим из первого дисконта).
    confirmed = discount_start_confirmed if discount_start_confirmed is not None else last.get("discount_start_confirmed")
    if confirmed is not True:
        return ([], False)
    raw_start = discount_started_at if discount_started_at is not None else last.get("discount_started_at")
    if raw_start is None:
        return ([], False)

    start_ts = _parse_ts(raw_start)
    last_ts = _ts(last)
    use_utc = _has_tz([*(_ts(s) for s in ordered), start_ts])
    start_ts_cmp = _to_comparable_ts(start_ts, use_utc)
    last_ts_cmp = _to_comparable_ts(last_ts, use_utc)
    if start_ts_cmp > last_ts_cmp:
        return ([], False)

    current_key = _comparability_key(last)
    if current_key is None:
        return ([], False)

    window_start = start_ts_cmp - timedelta(days=DAYS_REQUIRED)
    comparable_before_start = []
    eligible = []
    for s in ordered:
        s_ts_cmp = _to_comparable_ts(_ts(s), use_utc)
        if s_ts_cmp >= start_ts_cmp:
            continue
        if _comparability_key(s) != current_key:
            continue
        s_price = s.get("price")
        if s_price is None or s_price <= 0:
            continue
        comparable_before_start.append(s)
        if window_start <= s_ts_cmp < start_ts_cmp:
            eligible.append(s)

    if not eligible:
        return ([], False)

    completeness_confirmed = (
        history_complete_confirmed
        if history_complete_confirmed is not None
        else last.get("history_complete_confirmed")
    )
    comparable_before_ts = sorted(_to_comparable_ts(_ts(s), use_utc) for s in comparable_before_start)
    earliest_before_start = comparable_before_ts[0]
    has_sufficient_history = False
    if completeness_confirmed is True and earliest_before_start <= window_start:
        left_anchor = max(t for t in comparable_before_ts if t <= window_start)
        eligible_ts = sorted(_to_comparable_ts(_ts(s), use_utc) for s in eligible)
        points = [left_anchor, *eligible_ts, start_ts_cmp]
        max_gap = max(points[i] - points[i - 1] for i in range(1, len(points)))
        has_sufficient_history = max_gap <= timedelta(hours=MAX_HISTORY_GAP_HOURS)

    min_snap = min(eligible, key=lambda s: (s["price"], _to_comparable_ts(_ts(s), use_utc)))
    pre_min = min_snap["price"]
    if old > pre_min:
        snap_id = _snapshot_id(min_snap)
        snap_ref = _snapshot_ref(min_snap)
        snap_marker = f"ID: {snap_id}" if snap_id is not None else (f"havola: {snap_ref}" if snap_ref else None)
        snap_part = f", {snap_marker}" if snap_marker else ""
        text = (f"Chegirma boshlanishidan ({start_ts.isoformat()}) oldin 30 kun ichida "
                f"({_ts(min_snap).isoformat()}{snap_part}) aynan shu taklif {fmt(pre_min)} so'm narxda qayd etilgan, "
                f"lekin chizilgan narx {fmt(old)} so'm.")
        return ([Reason("A", "OLD_ABOVE_PRE_DISCOUNT_MIN", "FACT", text,
            {
                "pre_discount_min": pre_min,
                "pre_discount_min_at": _ts(min_snap).isoformat(),
                "pre_discount_min_snapshot_id": snap_id,
                "pre_discount_min_snapshot_ref": snap_ref,
                "claimed_old_price": old,
                "discount_started_at": start_ts.isoformat(),
                "discount_start_confirmed": True,
                "window_days": DAYS_REQUIRED,
                "seller_id": current_key[0],
                "sku_id": current_key[1],
                "terms": current_key[2],
                "comparable_snapshots": len(eligible),
            })], has_sufficient_history)
    return ([], has_sufficient_history)


def check_historical_30d(snapshots: list[dict],
                         discount_started_at: datetime | str | None = None, *,
                         discount_start_confirmed: bool | None = None,
                         history_complete_confirmed: bool | None = None) -> list[Reason]:
    """Исторический FACT только при подтверждённой дате начала скидки,
    совпадении продавца/SKU/условий и снимке в окне 30 дней строго до начала скидки."""
    reasons, _ = _evaluate_historical_30d(
        snapshots,
        discount_started_at=discount_started_at,
        discount_start_confirmed=discount_start_confirmed,
        history_complete_confirmed=history_complete_confirmed,
    )
    return reasons


def layer_a(snapshots: list[dict], shown_discount_pct: float | None, *,
            discount_started_at: datetime | str | None = None,
            discount_start_confirmed: bool | None = None,
            history_complete_confirmed: bool | None = None) -> list[Reason]:
    ordered = _sort_snapshots(snapshots)
    return (check_discount_arithmetic(ordered[-1], shown_discount_pct)
            + check_historical_30d(
                ordered,
                discount_started_at=discount_started_at,
                discount_start_confirmed=discount_start_confirmed,
                history_complete_confirmed=history_complete_confirmed,
            ))


# ---------------------------------------------------------------- слой B
def layer_b(snapshots: list[dict], market_prices: list[int]) -> list[Reason]:
    if not snapshots:
        return []
    old = _sort_snapshots(snapshots)[-1].get("old_price")
    valid_market = [p for p in market_prices if isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0]
    if not old or isinstance(old, bool) or old <= 0 or not valid_market:
        return []
    mx, md = max(valid_market), median(valid_market)
    reasons: list[Reason] = []
    if old > mx * MARKET_MAX_MARGIN:
        reasons.append(Reason("B", "OLD_ABOVE_MARKET_MAX", "SIGNAL",
            f"Chizilgan narx {fmt(old)} so'm, bozordagi eng yuqori narx esa {fmt(mx)} so'm (+{(old / mx - 1) * 100:.0f}%).",
            {"old_price": old, "market_max": mx, "market_median": md, "matches": len(valid_market)}))
    elif old > md * MARKET_MEDIAN_RATIO:
        reasons.append(Reason("B", "OLD_ABOVE_MARKET_MEDIAN", "SIGNAL",
            f"Chizilgan narx bozor medianasidan {old / md:.2f} baravar yuqori ({fmt(old)} va {fmt(md)} so'm).",
            {"old_price": old, "market_median": md, "matches": len(valid_market)}))
    return reasons


# ---------------------------------------------------------------- слой C
def layer_c(seller_stats: dict | None) -> list[Reason]:
    """seller_stats: {"products": int, "discounted_share": float, "same_ratio_share": float}."""
    if not seller_stats or seller_stats.get("products", 0) < SELLER_MIN_PRODUCTS:
        return []
    reasons: list[Reason] = []
    share = seller_stats.get("discounted_share", 0)
    if share >= SELLER_DISCOUNT_SHARE:
        reasons.append(Reason("C", "SELLER_ALWAYS_DISCOUNT", "SIGNAL",
            f"Sotuvchi katalogining {share * 100:.0f}% doim chegirmada.", dict(seller_stats)))
    same = seller_stats.get("same_ratio_share", 0)
    if same >= 0.5:
        reasons.append(Reason("C", "SELLER_SAME_MARKUP", "SIGNAL",
            f"Sotuvchi tovarlarining {same * 100:.0f}% ida eski narx joriy narxga bir xil koeffitsient bilan qo'yilgan.",
            dict(seller_stats)))
    return reasons


def layer_c_isolation_forest(sellers_features: list[dict[str, Any]], *, contamination: float = 0.15) -> dict[str, dict[str, Any]]:
    """Когортный анализ продавцов (слой C, Isolation Forest): выявляет аномальный профиль поведения продавца.

    Требует не менее 5 продавцов; при меньшем числе откатывается fail-closed (пустой словарь).
    """
    valid = [s for s in sellers_features if s.get("store_id") and (s.get("offers") or 0) >= 1]
    if len(valid) < 5:
        return {}
    import numpy as np
    from sklearn.ensemble import IsolationForest

    matrix = np.asarray(
        [
            [
                float(s.get("discounted_share", 0.0)),
                float(s.get("violation_rate", 0.0)),
                float(s.get("avg_price_vs_median", 1.0)),
                float(s.get("sync_rate", 0.0)),
                float(s.get("fake_discount_rate", 0.0)),
            ]
            for s in valid
        ],
        dtype=float,
    )
    clf = IsolationForest(
        n_estimators=100,
        contamination=min(0.4, max(0.05, contamination)),
        random_state=42,
    )
    preds = clf.fit_predict(matrix)
    raw_scores = -clf.score_samples(matrix)  # выше = более аномальный профиль
    lo, hi = float(raw_scores.min()), float(raw_scores.max())
    span = (hi - lo) or 1.0
    out: dict[str, dict[str, Any]] = {}
    for row, pred, score in zip(valid, preds, raw_scores):
        norm = round((float(score) - lo) / span, 3)
        is_anomaly = int(pred) == -1
        reason = None
        if is_anomaly:
            reason = Reason(
                "C",
                "SELLER_BEHAVIOR_ANOMALY",
                "SIGNAL",
                f"Do'konning narx va chegirma profili bozor me'yoridan sezilarli farq qiladi (Isolation Forest balli: {norm:.2f}).",
                {
                    "store_id": row["store_id"],
                    "anomaly_score": norm,
                    "violation_rate": round(float(row.get("violation_rate", 0.0)), 4),
                    "discounted_share": round(float(row.get("discounted_share", 0.0)), 4),
                    "avg_price_vs_median": round(float(row.get("avg_price_vs_median", 1.0)), 3),
                },
            ).as_dict()
        out[row["store_id"]] = {
            "store_id": row["store_id"],
            "is_anomaly": is_anomaly,
            "anomaly_score": norm,
            "reason": reason,
        }
    return out


def evaluate_seller_cohort(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Собирает поведенческие признаки по всем магазинам базы и прогоняет Layer C Isolation Forest."""
    offers = data.get("offers") or {}
    by_product: dict[str, list[int]] = {}
    for o in offers.values():
        by_product.setdefault(o["product_id"], []).append(o["prices"][-1])
    med_by_product = {pid: median(vals) for pid, vals in by_product.items() if vals}

    by_store: dict[str, dict[str, Any]] = {}
    for s in data.get("stores") or []:
        by_store[s["id"]] = {
            "store_id": s["id"], "store_name": s["name"], "offers": 0, "discounted": 0,
            "ratios": [], "violations": 0, "sync_events": 0, "fake_discounts": 0,
        }
    for o in offers.values():
        st = by_store.get(o["store_id"])
        if not st:
            continue
        st["offers"] += 1
        if o.get("old_price"):
            st["discounted"] += 1
        med = med_by_product.get(o["product_id"])
        if med:
            st["ratios"].append(o["prices"][-1] / med)
    for v in data.get("violations") or []:
        sids = v["evidence"].get("stores") if v["kind"] == "SYNC_INCREASE" else [v.get("store_id")]
        for sid in sids or []:
            st = by_store.get(sid)
            if not st:
                continue
            st["violations"] += 1
            if v["kind"] == "SYNC_INCREASE":
                st["sync_events"] += 1
            if v["kind"] == "FAKE_DISCOUNT":
                st["fake_discounts"] += 1

    features = []
    for st in by_store.values():
        n = st["offers"] or 1
        features.append({
            "store_id": st["store_id"],
            "store_name": st["store_name"],
            "offers": st["offers"],
            "discounted_share": round(st["discounted"] / n, 4),
            "violation_rate": round(st["violations"] / n, 4),
            "sync_rate": round(st["sync_events"] / n, 4),
            "fake_discount_rate": round(st["fake_discounts"] / n, 4),
            "avg_price_vs_median": round(sum(st["ratios"]) / len(st["ratios"]), 3) if st["ratios"] else 1.0,
        })
    scored = layer_c_isolation_forest(features)
    return sorted(
        [{**f, **(scored.get(f["store_id"]) or {"is_anomaly": False, "anomaly_score": 0.0, "reason": None})} for f in features],
        key=lambda r: (-r["anomaly_score"], r["store_id"]),
    )


# ---------------------------------------------------------------- слой E
def layer_e(snapshots: list[dict]) -> list[Reason]:
    if not snapshots:
        return []
    last = _sort_snapshots(snapshots)[-1]
    monthly = last.get("installment_monthly")
    months = last.get("installment_months")
    price = last.get("price")
    if (not monthly or not months or not price
            or isinstance(monthly, bool) or isinstance(months, bool) or isinstance(price, bool)
            or monthly <= 0 or months <= 0 or price <= 0):
        return []
    total = monthly * months
    if total <= price * (1 + INSTALLMENT_TOLERANCE):
        return []

    over = total - price
    over_pct = round(over / price * 100, 1)
    pct_str = f"{over_pct:.0f}" if float(over_pct).is_integer() else f"{over_pct:.1f}"

    raw_inst_terms = last.get("installment_terms")
    if isinstance(raw_inst_terms, dict):
        missing_terms = [k for k in INSTALLMENT_REQUIRED_TERMS if raw_inst_terms.get(k) is None]
    else:
        missing_terms = list(INSTALLMENT_REQUIRED_TERMS)

    explicit_complete = last.get("installment_terms_complete")
    if explicit_complete is False:
        terms_complete = False
    elif explicit_complete is True:
        terms_complete = True
    else:
        terms_complete = len(missing_terms) == 0

    if not terms_complete:
        text = (f"Muddatli to'lovning ma'lum to'lovlar yig'indisi: {fmt(monthly)} × {months} oy = {fmt(total)} so'm, "
                f"oddiy narxdan +{fmt(over)} so'm (+{pct_str}%). "
                "Boshlang'ich to'lov, majburiy komissiya, shartnoma shartlari va '0%' da'vosi noma'lum "
                "(bu to'liq qiymat emas) — farq o'zi yakuniy holatni o'zgartirmaydi.")
    else:
        text = (f"Muddatli to'lovning ma'lum to'lovlar yig'indisi: {fmt(monthly)} × {months} oy = {fmt(total)} so'm, "
                f"oddiy narxdan +{fmt(over)} so'm (+{pct_str}%). "
                "Farq yakuniy holatni avtomatik o'zgartirmaydi.")

    return [Reason("E", "INSTALLMENT_MARKUP", "INFO", text,
        {
            "monthly": monthly,
            "months": months,
            "total": total,
            "known_payments_sum": total,
            "is_full_cost": terms_complete,
            "price": price,
            "base_price_type": "regular",
            "overpay": over,
            "overpay_pct": over_pct,
            "terms_complete": terms_complete,
            "missing_terms": missing_terms,
            "affects_status": False,
        })]


# ---------------------------------------------------------------- слой F
def _frozen(snapshots: list[dict], key: str) -> tuple[int, int, int] | None:
    """Возвращает (значение, часы наблюдения именно этого счётчика, число снимков) либо None."""
    with_val = [s for s in snapshots if s.get(key) is not None and not isinstance(s.get(key), bool)]
    if len(with_val) < FROZEN_MIN_SNAPSHOTS:
        return None
    vals = [s[key] for s in with_val]
    hours = _span_seconds(_ts(with_val[0]), _ts(with_val[-1])) / 3600
    if hours >= FROZEN_MIN_HOURS and len(set(vals)) == 1 and vals[0] > 0:
        return (vals[0], round(hours), len(with_val))
    return None


def layer_f(snapshots: list[dict]) -> list[Reason]:
    if not snapshots:
        return []
    ordered = _sort_snapshots(snapshots)
    reasons: list[Reason] = []
    stock = _frozen(ordered, "stock_left")
    if stock is not None:
        val, hours, count = stock
        reasons.append(Reason("F", "STOCK_FROZEN", "SIGNAL",
            f"\"{val} dona xarid qilish mumkin\" yozuvi {hours} soat davomida o'zgarmagan.",
            {"value": val, "hours": hours, "snapshots": count}))
    carts = _frozen(ordered, "in_carts")
    if carts is not None:
        val, hours, count = carts
        reasons.append(Reason("F", "CARTS_FROZEN", "SIGNAL",
            f"\"{val} kishining savatida\" yozuvi {hours} soat davomida o'zgarmagan.",
            {"value": val, "hours": hours, "snapshots": count}))
    return reasons


# ---------------------------------------------------------------- слой D
D_MIN_SNAPSHOTS = 12
D_MIN_HOURS = 48
D_MAX_GAP_HOURS = 12
D_MIN_SEGMENT = 3
D_MIN_RISE_PCT = 10


def layer_d(snapshots: list[dict], *, discount_started_at: datetime | str | None = None,
            discount_start_confirmed: bool | None = None) -> tuple[list[Reason], dict]:
    """PELT по сопоставимым обычным ценам; короткая история не даёт сигнала."""
    coverage = {"status": "INSUFFICIENT_DATA", "reason": "NO_ACTIVE_DISCOUNT",
                "snapshots": 0, "hours_observed": 0.0,
                "required_snapshots": D_MIN_SNAPSHOTS, "required_hours": D_MIN_HOURS}
    if not snapshots:
        return [], coverage
    current = _sort_snapshots(snapshots)[-1]
    if not current.get("price") or (current.get("old_price") or 0) <= current["price"]:
        return [], coverage
    key = _comparability_key(current)
    if key is None:
        return [], {**coverage, "reason": "UNKNOWN_OFFER"}
    confirmed = (discount_start_confirmed if discount_start_confirmed is not None
                 else current.get("discount_start_confirmed"))
    start = discount_started_at if discount_started_at is not None else current.get("discount_started_at")
    if confirmed is not True or start is None:
        return [], {**coverage, "reason": "UNCONFIRMED_START"}
    start = _to_comparable_ts(_parse_ts(start), True)
    if start > _to_comparable_ts(_ts(current), True):
        return [], {**coverage, "reason": "UNCONFIRMED_START"}

    # Только обычные цены того же предложения; дубликаты не увеличивают покрытие.
    points = {}
    for row in snapshots:
        if _comparability_key(row) != key or not row.get("price") or row["price"] <= 0:
            continue
        ts = _to_comparable_ts(_ts(row), True)
        if not start - timedelta(days=7) <= ts <= start + timedelta(hours=24):
            continue
        if ts in points and points[ts]["price"] != row["price"]:
            return [], {**coverage, "reason": "CONFLICTING_OBSERVATIONS"}
        points[ts] = row

    times = sorted(points)
    hours = (times[-1] - times[0]).total_seconds() / 3600 if len(times) > 1 else 0
    coverage.update(snapshots=len(times), hours_observed=round(hours, 1))
    if len(times) < D_MIN_SNAPSHOTS:
        return [], {**coverage, "reason": "TOO_FEW_OBSERVATIONS"}
    if hours < D_MIN_HOURS:
        return [], {**coverage, "reason": "SHORT_HISTORY"}
    if any(b - a > timedelta(hours=D_MAX_GAP_HOURS) for a, b in zip(times, times[1:])):
        return [], {**coverage, "reason": "GAP_IN_HISTORY"}

    # Нормируем по медиане, чтобы штраф PELT не зависел от масштаба цен.
    import numpy as np
    import ruptures as rpt

    prices = [points[t]["price"] for t in times]
    ends = rpt.Pelt(model="l2", min_size=D_MIN_SEGMENT, jump=1).fit(
        np.asarray(prices, dtype=float) / median(prices)
    ).predict(pen=0.005)
    coverage.update(status="EVALUATED", reason=None)
    left = [0, *ends[:-1]]
    for i in range(len(ends) - 2):
        rise, fall = left[i + 1:i + 3]
        if times[rise] >= start or abs(times[fall] - start) > timedelta(hours=D_MAX_GAP_HOURS):
            continue
        base, peak, after = (median(prices[left[j]:ends[j]]) for j in range(i, i + 3))
        increase = (peak - base) / base * 100
        if increase < D_MIN_RISE_PCT or abs(after - base) > (peak - base) * 0.2:
            continue
        text = (f"Oddiy narx {fmt(base)} so'mdan {fmt(peak)} so'mga ko'tarilib, "
                f"chegirma boshlangan vaqt atrofida {fmt(after)} so'mga tushgan. Bu tekshiruv uchun signal.")
        return [Reason("D", "PRICE_SPIKE_BEFORE_DISCOUNT", "SIGNAL", text, {
            "baseline_price": base, "peak_price": peak, "after_price": after,
            "increase_pct": round(increase, 1),
            "rise_observed_at": times[rise].isoformat(), "fall_observed_at": times[fall].isoformat(),
            "discount_observed_at": start.isoformat(),
            "rise_snapshot_id": _snapshot_id(points[times[rise]]),
            "fall_snapshot_id": _snapshot_id(points[times[fall]]),
            "seller_id": key[0], "sku_id": key[1], "terms": key[2],
            "hours_observed": coverage["hours_observed"], "snapshots": len(times),
        })], coverage
    return [], coverage


# ---------------------------------------------------------------- итог
def analyze(snapshots: list[dict], *, shown_discount_pct: float | None = None,
            market_prices: list[int] | None = None, seller_stats: dict | None = None,
            discount_started_at: datetime | str | None = None,
            discount_start_confirmed: bool | None = None,
            history_complete_confirmed: bool | None = None) -> dict:
    """snapshots — по возрастанию времени, хотя бы один.
    Возвращает часть ответа /check: status, coverage, reasons, market, prices."""
    if not snapshots:
        raise ValueError("нужен хотя бы один снимок")
    snapshots = _sort_snapshots(snapshots)
    market_prices = market_prices or []

    arith_reasons = check_discount_arithmetic(snapshots[-1], shown_discount_pct)
    hist_reasons, has_confirmed_30d_history = _evaluate_historical_30d(
        snapshots,
        discount_started_at=discount_started_at,
        discount_start_confirmed=discount_start_confirmed,
        history_complete_confirmed=history_complete_confirmed,
    )
    d_reasons, d_coverage = layer_d(snapshots, discount_started_at=discount_started_at,
                                    discount_start_confirmed=discount_start_confirmed)
    reasons = (arith_reasons
               + hist_reasons
               + layer_b(snapshots, market_prices)
               + layer_c(seller_stats)
               + d_reasons
               + layer_e(snapshots)
               + layer_f(snapshots))

    last = snapshots[-1]
    has_discount = bool(last.get("old_price")) and last["old_price"] > last["price"]
    cov = coverage_days(snapshots)
    status_reasons = [r for r in reasons if r.layer != "E"]
    if any(r.severity == "FACT" for r in status_reasons):
        status = "FACT"
    elif any(r.severity == "SIGNAL" for r in status_reasons):
        status = "SIGNAL"
    elif has_discount and not has_confirmed_30d_history:
        status = "INSUFFICIENT_DATA"
    else:
        status = "NORMAL"

    old = last.get("old_price")
    return {
        "status": status,
        "coverage": {"days_observed": cov, "days_required": DAYS_REQUIRED, "snapshots": len(snapshots),
                     "D": d_coverage},
        "reasons": [r.as_dict() for r in sorted(reasons, key=lambda r: SEVERITY_ORDER.get(r.severity, 99))],
        "market": {
            "min": min(market_prices) if market_prices else None,
            "median": median(market_prices) if market_prices else None,
            "max": max(market_prices) if market_prices else None,
            "matches": len(market_prices),
        },
        "prices": {
            "current": last["price"],
            "old": old,
            "card": last.get("card_price"),
            "shown_discount_pct": shown_discount_pct if shown_discount_pct is not None
            else (round((old - last["price"]) / old * 100) if old else None),
        },
    }
