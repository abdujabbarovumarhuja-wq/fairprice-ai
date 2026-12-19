"""Consumer Growth API (/consumer/*): Price Alerts, Crowd-Reporting with automatic escalation,
Saved Baskets, and Receipt / Price-Tag Quick Check.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.app import consumer, db
from backend.app.demo import D, _D_LOCK
from backend.app.seller import _catalog, _market, _match
from ml import notices as N

router = APIRouter(prefix="/consumer", tags=["consumer-growth"])
CROWD_ESCALATION_THRESHOLD = 3


class AlertIn(BaseModel):
    product_id: str = Field(max_length=32)
    target_price: int = Field(gt=0, le=10**9)
    channel: Literal["telegram", "web", "email"] = "web"
    contact: str = Field(min_length=2, max_length=120)


@router.post("/alerts")
def create_price_alert(body: AlertIn) -> dict[str, Any]:
    ix = consumer._ix()
    if body.product_id not in ix["products"]:
        raise HTTPException(404, "Tovar topilmadi")
    alert = db.create_alert(body.product_id, body.target_price, body.channel, body.contact.strip())
    cur_min = min(consumer._current(body.product_id, s) for s in ix["by_product"][body.product_id])
    return {"source": "demo", **alert, "current_min_price": cur_min, "triggered_now": cur_min <= body.target_price}


@router.get("/alerts")
def get_price_alerts(contact: str | None = None) -> dict[str, Any]:
    ix = consumer._ix()
    items = []
    for al in db.list_alerts(contact=contact.strip() if contact else None, active_only=True):
        pid = al["product_id"]
        cur_min = min((consumer._current(pid, s) for s in ix["by_product"].get(pid, ())), default=None)
        items.append({**al, "current_min_price": cur_min,
                      "triggered_now": cur_min is not None and cur_min <= al["target_price"]})
    return {"source": "demo", "items": items}


@router.post("/alerts/{alert_id}/cancel")
def cancel_price_alert(alert_id: str) -> dict[str, Any]:
    if not db.deactivate_alert(alert_id):
        raise HTTPException(404, "Bildirishnoma topilmadi")
    return {"source": "demo", "id": alert_id, "active": False}


class ReportIn(BaseModel):
    product_id: str = Field(max_length=32)
    store_id: str = Field(max_length=32)
    kind: Literal["FAKE_DISCOUNT", "WRONG_PRICE", "SHELF_MISMATCH", "EXPIRED_PROMO"] = "WRONG_PRICE"
    reported_price: int | None = Field(default=None, gt=0, le=10**9)
    note: str = Field(min_length=3, max_length=400)


@router.post("/reports")
def submit_crowd_report(body: ReportIn) -> dict[str, Any]:
    d = D()
    key = f"{body.product_id}|{body.store_id}"
    if key not in d["offers"]:
        raise HTTPException(404, "Taklif topilmadi")
    report, count = db.create_report(body.product_id, body.store_id, body.kind, body.reported_price, body.note.strip())
    escalated = False
    violation_id = None
    if count >= CROWD_ESCALATION_THRESHOLD:
        with _D_LOCK:
            existing = next(
                (v for v in d["violations"] if v["kind"] == "CROWD_REPORT"
                 and v.get("product_id") == body.product_id and v.get("store_id") == body.store_id),
                None,
            )
            if existing is None:
                sname = next((s["name"] for s in d["stores"] if s["id"] == body.store_id), body.store_id)
                pname = next((p[1] for p in d["products"] if p[0] == body.product_id), body.product_id)
                vid = f"v_{len(d['violations']) + 1}"
                d["violations"].append({
                    "id": vid, "kind": "CROWD_REPORT", "severity": "SIGNAL",
                    "store_id": body.store_id, "store_name": sname,
                    "product_id": body.product_id, "product_name": pname,
                    "summary_uz": f"{sname}: {pname} bo'yicha {count} ta iste'molchi shikoyati tushdi ({body.kind}).",
                    "evidence": {"reports_count": count, "report_kind": body.kind,
                                 "reported_price": body.reported_price, "latest_note": body.note.strip()},
                    "recommendation": N.recommend("REVIEW"),
                    "source": "demo",
                })
                consumer._index_for.cache_clear()
                db.log_audit("crowd", "system", "CROWD_ESCALATED", "violation", vid,
                             {"product_id": body.product_id, "store_id": body.store_id, "reports_count": count})
                escalated, violation_id = True, vid
            else:
                existing["evidence"]["reports_count"] = count
                existing["evidence"]["latest_note"] = body.note.strip()
                escalated, violation_id = True, existing["id"]
    return {"source": "demo", "report": report, "pair_reports_count": count,
            "escalated": escalated, "violation_id": violation_id}


class SavedBasketLine(BaseModel):
    product_id: str = Field(max_length=32)
    qty: int = Field(ge=1, le=20)


class SavedBasketIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    items: list[SavedBasketLine] = Field(min_length=1, max_length=12)
    id: str | None = Field(default=None, max_length=32)


@router.get("/baskets")
def get_saved_baskets() -> dict[str, Any]:
    return {"source": "demo", "items": db.list_baskets()}


@router.post("/baskets")
def create_or_update_basket(body: SavedBasketIn) -> dict[str, Any]:
    ix = consumer._ix()
    unknown = [line.product_id for line in body.items if line.product_id not in ix["products"]]
    if unknown:
        raise HTTPException(404, f"Tovar topilmadi: {','.join(unknown)}")
    saved = db.save_basket(body.name.strip(), [line.model_dump() for line in body.items], basket_id=body.id)
    return {"source": "demo", **saved}


@router.post("/baskets/{basket_id}/delete")
def remove_saved_basket(basket_id: str) -> dict[str, Any]:
    if not db.delete_basket(basket_id):
        raise HTTPException(404, "Savat topilmadi")
    return {"source": "demo", "deleted": True, "id": basket_id}


class ReceiptItem(BaseModel):
    name: str = Field(min_length=1, max_length=140)
    price: int = Field(gt=0, le=10**9)


class ReceiptCheckIn(BaseModel):
    store_name: str | None = Field(default=None, max_length=80)
    items: list[ReceiptItem] = Field(min_length=1, max_length=50)


@router.post("/check-receipt")
def check_receipt(body: ReceiptCheckIn) -> dict[str, Any]:
    """Chek / peshtaxta narxlarini FairPrice katalogi bilan solishtirib ortiqcha to'lovni hisoblaydi."""
    catalog = _catalog()
    rows, total_paid, total_min, matched = [], 0, 0, 0
    for item in body.items:
        total_paid += item.price
        m = _match(item.name, item.price, catalog)
        if not m:
            rows.append({"name": item.name, "paid": item.price, "matched": False, "market": None, "overpay": 0})
            total_min += item.price
            continue
        info, conf = m
        mkt = _market(info["product_id"])
        matched += 1
        min_p = mkt["min"] if mkt else item.price
        total_min += min_p
        overpay = max(0, item.price - min_p)
        rows.append({
            "name": item.name, "paid": item.price, "matched": True,
            "product_id": info["product_id"], "catalog_name": info["base"], "confidence": conf,
            "market": mkt, "overpay": overpay,
            "flag": "high" if mkt and item.price >= mkt["median"] * 1.25 else "ok",
        })
    return {
        "source": "demo", "store_name": body.store_name, "matched": matched, "total_items": len(body.items),
        "total_paid": total_paid, "potential_min_total": total_min,
        "potential_saving": max(0, total_paid - total_min), "rows": rows,
    }
