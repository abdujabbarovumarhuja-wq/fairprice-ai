"""Regulator Pro API (/demo/*): persistent case lifecycle, RBAC audit log, Layer C Isolation Forest,
geo-analytics by region, crowd-report queue, and weekly executive Excel report export.
"""
from __future__ import annotations

import io
from collections import defaultdict
from statistics import mean, median
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from backend.app import db
from backend.app.demo import D
from backend.app.inspector_auth import require_inspector_auth, require_inspector_role
from ml.analyze import evaluate_seller_cohort

router = APIRouter(prefix="/demo", tags=["regulator-pro"])


class CaseDecisionIn(BaseModel):
    status: Literal["NEW", "IN_REVIEW", "INFO_REQUESTED", "CONFIRMED", "DISMISSED", "ESCALATED"]
    decision: Literal["confirm", "reject"] | None = None
    comment: str | None = Field(default=None, max_length=1000)


@router.get("/cases/decisions", dependencies=[Depends(require_inspector_auth)])
def get_case_decisions() -> dict[str, Any]:
    return {"source": "demo", "decisions": db.list_case_decisions()}


@router.post("/cases/{case_id}/decision", dependencies=[Depends(require_inspector_role("inspector", "senior_inspector", "admin"))])
def set_case_decision(case_id: str, body: CaseDecisionIn, request: Request) -> dict[str, Any]:
    d = D()
    if not any(v["id"] == case_id for v in d["violations"]):
        raise HTTPException(404, "Ish topilmadi")
    actor = getattr(request.state, "inspector_user", "inspector")
    role = getattr(request.state, "inspector_role", "inspector")
    saved = db.save_case_decision(
        case_id,
        status=body.status,
        decision=body.decision,
        comment=(body.comment or "").strip() or None,
        actor=actor,
        role=role,
    )
    return {"source": "demo", **saved}


@router.get("/audit", dependencies=[Depends(require_inspector_auth)])
def get_audit_log(limit: int = 100, target_id: str | None = None) -> dict[str, Any]:
    return {"source": "demo", "items": db.list_audit(limit=limit, target_id=target_id)}


@router.get("/seller-anomalies", dependencies=[Depends(require_inspector_auth)])
def seller_anomalies() -> dict[str, Any]:
    """Layer C Isolation Forest cohort analysis across all stores."""
    rows = evaluate_seller_cohort(D())
    return {
        "source": "demo",
        "method": "IsolationForest",
        "stores_evaluated": len(rows),
        "anomalies": sum(1 for r in rows if r["is_anomaly"]),
        "items": rows,
    }


@router.get("/geo-analytics", dependencies=[Depends(require_inspector_auth)])
def geo_analytics() -> dict[str, Any]:
    """Viloyat / shaharlar kesimida narx darajasi, buzilishlar va halollik indeksi."""
    d = D()
    stores_by_id = {s["id"]: s for s in d["stores"]}
    by_product: dict[str, list[int]] = defaultdict(list)
    for o in d["offers"].values():
        by_product[o["product_id"]].append(o["prices"][-1])
    med_by_product = {pid: median(vals) for pid, vals in by_product.items() if vals}

    regions: dict[str, dict[str, Any]] = {}
    for s in d["stores"]:
        city = s.get("city") or "Toshkent"
        reg = regions.setdefault(city, {
            "region": city, "stores": 0, "offers": 0, "ratios": [],
            "fact_violations": 0, "signal_violations": 0, "flagged_offers": set(),
        })
        reg["stores"] += 1

    for o in d["offers"].values():
        st = stores_by_id.get(o["store_id"])
        if not st:
            continue
        reg = regions[st.get("city") or "Toshkent"]
        reg["offers"] += 1
        med = med_by_product.get(o["product_id"])
        if med:
            reg["ratios"].append(100.0 * o["prices"][-1] / med)

    for v in d["violations"]:
        sids = v["evidence"].get("stores") if v["kind"] == "SYNC_INCREASE" else [v.get("store_id")]
        for sid in sids or []:
            st = stores_by_id.get(sid)
            if not st:
                continue
            reg = regions[st.get("city") or "Toshkent"]
            if v.get("severity") == "FACT":
                reg["fact_violations"] += 1
            else:
                reg["signal_violations"] += 1
            if v.get("product_id"):
                reg["flagged_offers"].add((v["product_id"], sid))

    out = []
    for city, reg in sorted(regions.items()):
        offers = reg["offers"]
        clean = max(0, offers - len(reg["flagged_offers"]))
        out.append({
            "region": city,
            "stores": reg["stores"],
            "offers": offers,
            "price_index": round(mean(reg["ratios"]), 2) if reg["ratios"] else 100.0,
            "fact_violations": reg["fact_violations"],
            "signal_violations": reg["signal_violations"],
            "violations_total": reg["fact_violations"] + reg["signal_violations"],
            "clean_index": round(100.0 * clean / offers, 1) if offers else 100.0,
        })
    out.sort(key=lambda r: (-r["violations_total"], r["region"]))
    return {"source": "demo", "as_of": d["now"], "regions": out}


@router.get("/crowd-reports", dependencies=[Depends(require_inspector_auth)])
def get_crowd_reports(limit: int = 100) -> dict[str, Any]:
    return {"source": "demo", "items": db.list_reports(limit=limit)}


@router.get("/reports/weekly.xlsx", dependencies=[Depends(require_inspector_auth)])
def weekly_excel_report(request: Request) -> Response:
    """Rahbariyat uchun ko'p varaqli haftalik Excel hisoboti (Umumiy, Buzilishlar, Viloyatlar, Do'konlar riski)."""
    from openpyxl import Workbook

    d = D()
    wb = Workbook()

    ws_sum = wb.active
    ws_sum.title = "Umumiy"
    ws_sum.append(["Ko'rsatkich", "Qiymat"])
    ws_sum.append(["Sana (demo)", d["now"]])
    ws_sum.append(["Do'konlar soni", len(d["stores"])])
    ws_sum.append(["Tovarlar soni", len(d["products"])])
    ws_sum.append(["Takliflar soni", len(d["offers"])])
    ws_sum.append(["Jami buzilish va signallar", len(d["violations"])])
    ws_sum.append(["Halol takliflar indeksi (%)", d["index"]["score"]])

    ws_viol = wb.create_sheet("Buzilishlar")
    ws_viol.append(["ID", "Turi", "Daraja", "Do'kon", "Tovar", "Qisqacha izoh"])
    for v in d["violations"]:
        ws_viol.append([v["id"], v["kind"], v["severity"], v.get("store_name") or "—", v.get("product_name") or "—", v.get("summary_uz") or ""])

    ws_geo = wb.create_sheet("Viloyatlar")
    ws_geo.append(["Hudud", "Do'konlar", "Takliflar", "Narx indeksi", "FAKT", "SIGNAL", "Halol indeks (%)"])
    for r in geo_analytics()["regions"]:
        ws_geo.append([r["region"], r["stores"], r["offers"], r["price_index"], r["fact_violations"], r["signal_violations"], r["clean_index"]])

    ws_risk = wb.create_sheet("Do'konlar riski")
    ws_risk.append(["Do'kon ID", "Do'kon nomi", "Takliflar", "Buzilish ulushi", "IsolationForest ball", "Anomaliya"])
    for s in evaluate_seller_cohort(d):
        ws_risk.append([s["store_id"], s["store_name"], s["offers"], s["violation_rate"], s["anomaly_score"], "Ha" if s["is_anomaly"] else "Yo'q"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    actor = getattr(request.state, "inspector_user", "inspector")
    role = getattr(request.state, "inspector_role", "inspector")
    db.log_audit(actor, role, "EXPORT_WEEKLY_XLSX", "report", "weekly", {"violations": len(d["violations"])})

    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="fairprice_weekly_report.xlsx"',
            "Cache-Control": "private, no-store",
        },
    )
