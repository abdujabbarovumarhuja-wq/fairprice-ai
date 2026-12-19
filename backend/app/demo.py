"""API демо-платформы: /demo/* — синтетические данные (demodata/generate.py), изолированы от реальной БД.

Контракт — docs/api-contract.md, раздел «Демо-платформа». Всё помечено "source": "demo".
Состояние (новые уведомления, решения инспектора) хранится в памяти процесса.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import floor, isfinite
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.app.inspector_auth import require_inspector_auth
from backend.app.legal import legal_for
from demodata import i18n as _i18n
from ml import notices as N

_GENERAL_CATEGORY_I18N = {
    "uz": "Umumiy toifa",
    "ru": "Общая категория",
    "en": "General category",
}

router = APIRouter(prefix="/demo", tags=["demo"])
_D: dict | None = None
_D_LOCK = RLock()
_REVIEWS: list[dict] = []
_INDEX_CACHE: tuple[tuple[int, int, int, int, int], dict[str, Any]] | None = None


def D() -> dict:
    global _D
    if _D is None:
        with _D_LOCK:
            if _D is None:
                from demodata.generate import build
                _D = build()
    return _D


def _demo_index() -> dict[str, Any]:
    """O(1) индексы поверх D(); автоматически обновляются при добавлении магазинов/товаров/нарушений."""
    global _INDEX_CACHE
    d = D()
    sig = (id(d), len(d["products"]), len(d["offers"]), len(d["violations"]), len(d["stores"]))
    if _INDEX_CACHE is not None and _INDEX_CACHE[0] == sig:
        return _INDEX_CACHE[1]
    products_by_id = {p[0]: p for p in d["products"]}
    store_names = {s["id"]: s["name"] for s in d["stores"]}
    offers_by_product: dict[str, list[str]] = defaultdict(list)
    for key in d["offers"]:
        pid, sid = key.split("|", 1)
        offers_by_product[pid].append(sid)
    flags_by_offer: dict[tuple[str, str], list[str]] = defaultdict(list)
    for v in d["violations"]:
        pid = v.get("product_id")
        if not pid:
            continue
        if v.get("store_id"):
            flags_by_offer[(pid, v["store_id"])].append(v["kind"])
        for sid in v["evidence"].get("stores") or []:
            if sid != v.get("store_id"):
                flags_by_offer[(pid, sid)].append(v["kind"])
    ix = {
        "products": products_by_id,
        "stores": store_names,
        "offers_by_product": dict(offers_by_product),
        "flags": dict(flags_by_offer),
    }
    _INDEX_CACHE = (sig, ix)
    return ix


def _next_notice_id(d: dict) -> str:
    highest = 0
    for n in d["notices"]:
        nid = str(n.get("id") or "")
        if nid.startswith("n_") and nid[2:].isdigit():
            highest = max(highest, int(nid[2:]))
    return f"n_{max(highest, len(d['notices'])) + 1}"


def _now() -> datetime:
    return datetime.fromisoformat(D()["now"].replace("Z", "+00:00"))


_IMG_DIR = Path(__file__).resolve().parents[2] / "frontend" / "consumer" / "img"


def _image(pid: str) -> str:
    """Фото лежит в frontend/consumer/img/<slug>.jpg (или под коротким старым именем). Нет файла — заглушка:
    новые фото подхватываются без правки кода."""
    from demodata.generate import IMAGE_ALIASES

    slug = D().get("images", {}).get(pid)
    for name in (slug, IMAGE_ALIASES.get(slug)):
        if name and (_IMG_DIR / f"{name}.jpg").exists():
            return f"/consumer/img/{name}.jpg"
    return "/consumer/img/placeholder.svg"


def _products_by_id() -> dict[str, tuple]:
    return _demo_index()["products"]


def _ensure_lang_dict(raw: dict | None, fallback: str) -> dict[str, str]:
    d = raw or {}
    uz = str(d.get("uz") or fallback)
    ru = str(d.get("ru") or uz)
    en = str(d.get("en") or uz)
    return {"uz": uz, "ru": ru, "en": en}


def _product_i18n(pid: str, p: tuple) -> dict[str, Any]:
    meta = D().get("product_meta", {}).get(pid, {})
    brand = str(meta.get("brand") or "")
    name_raw = meta.get("name_i18n")
    if not name_raw and meta.get("base"):
        base_map = meta.get("base_i18n") or _i18n.BASE.get(meta["base"])
        if isinstance(base_map, tuple):
            base_map = dict(zip(_i18n.LANGS, base_map))
        if isinstance(base_map, dict):
            name_raw = {k: f"{v} «{brand}»" if brand else v for k, v in base_map.items()}
    pack_raw = meta.get("pack_i18n") or _i18n.pack_i18n(p[2])
    cat_raw = meta.get("subcategory_i18n") or (
        _i18n.subcategory_i18n(p[6]) if p[6] in _i18n.SUBCATEGORY else None
    )
    return {
        "brand": brand,
        "name_i18n": _ensure_lang_dict(name_raw, p[1]),
        "pack_i18n": _ensure_lang_dict(pack_raw, p[2]),
        "category_i18n": _ensure_lang_dict(cat_raw, p[6]),
    }


def _product(pid: str) -> dict:
    p = _demo_index()["products"].get(pid)
    if p is None:
        raise HTTPException(404, "Tovar topilmadi")
    extra = _product_i18n(pid, p)
    return {"id": p[0], "name": p[1], "pack": p[2], "unit": p[3], "qty": p[4], "base_price": p[5],
            "category": p[6], "image": _image(p[0]), **extra}


def _store_name(sid: str) -> str:
    return _demo_index()["stores"].get(sid, sid)


def _flags(pid: str, sid: str) -> list[str]:
    return list(_demo_index()["flags"].get((pid, sid), ()))


def _offer_view(pid: str, sid: str, history: bool = False, prod: dict | None = None) -> dict:
    o = D()["offers"][f"{pid}|{sid}"]
    p = prod if prod is not None else _product(pid)
    price = o["prices"][-1]
    flags = _flags(pid, sid)
    if "FAKE_DISCOUNT" in flags:
        badge = "FAKE_DISCOUNT"
    elif o["old_price"] and o["verdict"]["status"] == "NORMAL":
        badge = "HONEST_DISCOUNT"
    elif flags:
        badge = flags[0]
    else:
        badge = "OK"
    out = {"store_id": sid, "store_name": _store_name(sid), "price": price, "old_price": o["old_price"],
           "unit_price": round(price / p["qty"]), "unit": p["unit"], "badge": badge, "flags": flags,
           "verdict": o["verdict"]}
    if history:
        from demodata.generate import _iso, _ts
        out["history"] = [{"ts": _iso(_ts(i)), "price": v} for i, v in enumerate(o["prices"])]
    return out


def _notice_view(n: dict) -> dict:
    v = dict(n)
    sub = datetime.fromisoformat(n["submitted_at"].replace("Z", "+00:00"))
    eff = datetime.fromisoformat(n["effective_at"].replace("Z", "+00:00"))
    left = (eff - _now()).total_seconds() / 3600
    v["hours_left"] = max(0.0, round(left, 1)) if n["status"] == "PENDING" else None
    v["lead_hours"] = round((eff - sub).total_seconds() / 3600, 2)
    v.setdefault("sender_type", "marketplace" if n["kind"] == "COMMISSION" else "seller")
    prod = _product(n["product_id"]) if n.get("product_id") else None
    if not v.get("category"):
        v["category"] = prod["category"] if prod else "Umumiy toifa"
    if prod:
        v["product_name_i18n"] = prod["name_i18n"]
        v["category_i18n"] = prod["category_i18n"]
    else:
        cat_text = v.get("category") or "Umumiy toifa"
        v["category_i18n"] = (
            _GENERAL_CATEGORY_I18N
            if cat_text == "Umumiy toifa"
            else {"uz": cat_text, "ru": cat_text, "en": cat_text}
        )
    v.setdefault("synthetic_scenario", False)
    v["unread"] = n["status"] in ("PENDING", "SUSPICIOUS")
    return v


@router.get("/meta")
def meta() -> dict:
    d = D()
    stores = [{k: v for k, v in s.items() if k != "city_i18n"} for s in d["stores"]]
    return {"source": "demo", "now": d["now"], "history_days": d["history_days"], "stores": stores,
            "marketplaces": d["marketplaces"], "note": "Namoyish uchun yaratilgan sintetik ma'lumot."}


@router.get("/products")
def products(q: str | None = None) -> list[dict]:
    ix = _demo_index()
    ql = q.lower() if q else None
    out = []
    for p in D()["products"]:
        if ql and ql not in p[1].lower() and ql not in p[6].lower():
            continue
        prod = _product(p[0])
        offers = [_offer_view(p[0], sid, prod=prod) for sid in ix["offers_by_product"].get(p[0], ())]
        offers.sort(key=lambda o: o["unit_price"])
        out.append({**prod, "source": "demo", "cheapest": offers[0] if offers else None, "offers": offers})
    return out


@router.get("/products/{pid}")
def product(pid: str) -> dict:
    p = _product(pid)
    ix = _demo_index()
    offers = [_offer_view(pid, sid, history=True, prod=p) for sid in ix["offers_by_product"].get(pid, ())]
    offers.sort(key=lambda o: o["unit_price"])
    return {**p, "source": "demo", "cheapest": offers[0] if offers else None, "offers": offers}


@router.get("/basket")
def basket(items: str) -> dict:
    ids = [i for i in items.split(",") if i]
    if not ids:
        raise HTTPException(400, "items bo'sh")
    for i in ids:
        _product(i)
    totals = []
    for s in D()["stores"]:
        keys = [f"{i}|{s['id']}" for i in ids]
        if all(k in D()["offers"] for k in keys):
            lines = [{"product_id": i, "price": D()["offers"][f"{i}|{s['id']}"]["prices"][-1],
                      "flags": _flags(i, s["id"])} for i in ids]
            totals.append({"store_id": s["id"], "store_name": s["name"], "total": sum(x["price"] for x in lines),
                           "flagged_items": sum(1 for x in lines if x["flags"]), "lines": lines})
    totals.sort(key=lambda t: t["total"])
    best = totals[0] if totals else None
    saving = (totals[1]["total"] - best["total"]) if len(totals) > 1 else 0
    return {"source": "demo", "items": ids, "stores": totals, "cheapest": best, "saving_vs_next": saving}


@router.get("/notices", dependencies=[Depends(require_inspector_auth)])
def notices(status: str | None = None, kind: str | None = None) -> list[dict]:
    items = [n for n in D()["notices"] if (not status or n["status"] == status) and (not kind or n["kind"] == kind)]
    return [_notice_view(n) for n in sorted(items, key=lambda n: n["submitted_at"], reverse=True)]


@router.get("/notices/{nid}", dependencies=[Depends(require_inspector_auth)])
def notice(nid: str) -> dict:
    for n in D()["notices"]:
        if n["id"] == nid:
            return _notice_view(n)
    raise HTTPException(404, "Xabarnoma topilmadi")


class NoticeIn(BaseModel):
    kind: Literal["PRICE", "COMMISSION"]
    store_id: str
    product_id: str | None = None
    old: float
    new: float
    reason: str
    effective_at: str | None = None
    category: str | None = None


@router.post("/notices", dependencies=[Depends(require_inspector_auth)])
def submit_notice(body: NoticeIn) -> dict:
    d = D()
    if body.kind == "PRICE":
        if not body.product_id or f"{body.product_id}|{body.store_id}" not in d["offers"]:
            raise HTTPException(400, "Bu do'konda bunday tovar yo'q")
        prod = _product(body.product_id)
        pname = prod["name"]
        pcat = body.category or prod["category"]
    else:
        if body.store_id not in {m["id"] for m in d["marketplaces"]}:
            raise HTTPException(400, "Noma'lum marketplace")
        pname = None
        pcat = body.category or "Umumiy toifa"
    sname = next((s["name"] for s in [*d["stores"], *d["marketplaces"]] if s["id"] == body.store_id), body.store_id)
    minimum = 0 if body.kind == "COMMISSION" else 1
    if (not isfinite(body.old) or not isfinite(body.new) or not minimum <= body.old < body.new
            or (body.kind == "COMMISSION" and body.new > 100)):
        raise HTTPException(400, "Yangi qiymat oldingisidan katta va to‘g‘ri bo‘lishi kerak")
    sub = _now()
    try:
        eff = (datetime.fromisoformat(body.effective_at.replace("Z", "+00:00")) if body.effective_at is not None
               else sub + timedelta(hours=N.NOTICE_MIN_HOURS))
        if eff.tzinfo is None:
            raise ValueError("no time zone")
        eff = eff.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise HTTPException(400, "Boshlanish vaqti noto‘g‘ri yoki vaqt mintaqasi ko‘rsatilmagan") from None
    if eff < sub:
        raise HTTPException(400, "Boshlanish vaqti o‘tib ketgan")
    lead = (eff - sub).total_seconds() / 3600
    if lead < N.NOTICE_MIN_HOURS:
        status, rec = "SUSPICIOUS", N.recommend("TOO_LATE", {"lead_hours": floor(lead * 10) / 10})
    elif body.kind == "COMMISSION" and N.commission_jump(body.old, body.new):
        status, rec = "PENDING", N.recommend("COMMISSION_JUMP")
    else:
        status, rec = "PENDING", N.recommend("PENDING")
    with _D_LOCK:
        n = {"id": _next_notice_id(d), "kind": body.kind, "store_id": body.store_id, "store_name": sname,
             "sender_type": "marketplace" if body.kind == "COMMISSION" else "seller",
             "synthetic_scenario": False,
             "category": pcat,
             "product_id": body.product_id, "product_name": pname, "old": body.old, "new": body.new,
             "unit": "so'm" if body.kind == "PRICE" else "%", "reason": body.reason,
             "submitted_at": d["now"], "effective_at": eff.isoformat().replace("+00:00", "Z"),
             "status": status, "recommendation": rec, "source": "demo"}
        d["notices"].append(n)
    return _notice_view(n)


class ReviewIn(BaseModel):
    decision: Literal["confirm", "reject"]
    comment: str | None = None


@router.post("/notices/{nid}/review", dependencies=[Depends(require_inspector_auth)])
def review_notice(nid: str, body: ReviewIn) -> dict:
    with _D_LOCK:
        for n in D()["notices"]:
            if n["id"] == nid:
                n["status"] = "APPROVED" if body.decision == "confirm" else "REJECTED"
                _REVIEWS.append({"notice_id": nid, "decision": body.decision, "comment": body.comment})
                if n.get("seller_request"):
                    from backend.app import seller      # do'kon so'rovining holati qayta ishga tushganda ham saqlansin
                    if body.decision == "confirm" and n.get("kind") == "COMMISSION":
                        with seller.LOCK:
                            s = seller.SELLERS.get(n["store_id"])
                            if s is not None:
                                s["commission_pct"] = n["new"]
                    seller.save()
                return _notice_view(n)
    raise HTTPException(404, "Xabarnoma topilmadi")


def _violation_view(v: dict, pmap: dict[str, tuple]) -> dict:
    out = dict(v)
    out["legal"] = legal_for(v["kind"])
    pid = v.get("product_id")
    if pid and pid in pmap:
        extra = _product_i18n(pid, pmap[pid])
        out["product_name_i18n"] = extra["name_i18n"]
        out["pack_i18n"] = extra["pack_i18n"]
    return out


@router.get("/violations", dependencies=[Depends(require_inspector_auth)])
def violations(kind: str | None = None, severity: str | None = None) -> list[dict]:
    pmap = _products_by_id()
    return [
        _violation_view(v, pmap)
        for v in D()["violations"]
        if (not kind or v["kind"] == kind) and (not severity or v["severity"] == severity)
    ]


@router.get("/cartels", dependencies=[Depends(require_inspector_auth)])
def cartels() -> list[dict]:
    pmap = _products_by_id()
    return [_violation_view(v, pmap) for v in D()["violations"] if v["kind"] == "SYNC_INCREASE"]


@router.get("/commissions", dependencies=[Depends(require_inspector_auth)])
def commissions() -> dict[str, Any]:
    d = D()
    return {"source": "demo", "marketplaces": d["marketplaces"], "history": d["commission_history"],
            "notices": [_notice_view(n) for n in d["notices"] if n["kind"] == "COMMISSION"]}


@router.get("/index", dependencies=[Depends(require_inspector_auth)])
def index() -> dict:
    return {**D()["index"], "source": "demo"}


def _detection_metrics(d: dict) -> dict[str, Any]:
    """Проверка детекторов по «листу ответов» синтетической базы: найдено / ожидалось по каждому виду нарушения."""
    expected = {(k, g["product_id"], None if k == "SYNC_INCREASE" else g["store_id"])
                for g in d["ground_truth"] for k in g["kinds"]}
    found = {(v["kind"], v["product_id"], v["store_id"]) for v in d["violations"]}

    def score(exp: set, got: set) -> dict[str, Any]:
        tp = len(exp & got)
        p = tp / len(got) if got else None
        r = tp / len(exp) if exp else None
        return {"expected": len(exp), "found": len(got), "true_positive": tp,
                "precision": None if p is None else round(p, 4), "recall": None if r is None else round(r, 4)}

    kinds = sorted({k for k, *_ in expected | found})
    total = score(expected, found)
    p, r = total["precision"], total["recall"]
    f1 = round(2 * p * r / (p + r), 4) if p and r else None
    f15 = round(3.25 * p * r / (2.25 * p + r), 4) if p and r else None   # F-beta, beta = 1.5 (recall важнее)
    return {"labeled": len(expected), "precision": p, "recall": r, "f1": f1, "f1_5": f15,
            "by_kind": [{"kind": k, **score({e for e in expected if e[0] == k}, {x for x in found if x[0] == k})}
                        for k in kinds]}


@router.get("/metrics", dependencies=[Depends(require_inspector_auth)])
def metrics() -> dict[str, Any]:
    """Качество детекции на синтетической базе (ground_truth заложен генератором) + качество сопоставления товаров."""
    from ml.insights import snapshot

    matching = (snapshot().get("matching") or {}).get("metrics") or []
    from ml.evaluate import load

    return {"source": "demo", "synthetic": True, **_detection_metrics(D()),
            "matching": [m for m in matching if m.get("status") == "measured"],
            "evaluation": load()}          # устойчивость на других базах, чувствительность порогов, доля проверенных текстов


@router.get("/public-summary")
def public_summary() -> dict[str, Any]:
    """Публичная сводка для витринных виджетов главной: без уведомлений, решений и внутренних ID."""
    d = D()
    offer_severities: dict[str, str] = {}
    store_violation_counts: dict[str, int] = {}
    for v in d["violations"]:
        pid = v.get("product_id")
        sid = v.get("store_id")
        if pid and sid:
            key = f"{pid}|{sid}"
            if v.get("severity") == "FACT":
                offer_severities[key] = "FACT"
            elif key not in offer_severities:
                offer_severities[key] = "SIGNAL"
        if sid:
            store_violation_counts[sid] = store_violation_counts.get(sid, 0) + 1

    recent_signals = [
        {
            "severity": v["severity"],
            "kind": v["kind"],
            "summary_uz": v.get("summary_uz") or v["kind"],
        }
        for v in d["violations"][:6]
    ]
    return {
        "source": "demo",
        "note": "Namoyish uchun yaratilgan sintetik ma'lumot.",
        "index": {
            "score": d["index"]["score"],
            "offers": d["index"]["offers"],
        },
        "violations_total": len(d["violations"]),
        "offer_severities": offer_severities,
        "store_violation_counts": store_violation_counts,
        "recent_signals": recent_signals,
    }
