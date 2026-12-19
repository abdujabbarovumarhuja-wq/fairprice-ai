"""Валидация импорта прайс-листа магазина в демо-платформе (POST /demo/import/validate).

Только проверка без изменения состояния демо-набора. Поддерживает JSON и text/csv.
Использует ml.notices.detect_increases / check_notice и данные backend.app.demo.D().
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from backend.app.demo import D
from backend.app.inspector_auth import require_inspector_auth
from ml import notices as N

router = APIRouter(prefix="/demo", tags=["demo"])

MAX_IMPORT_ROWS = 1000
MAX_IMPORT_BYTES = 2 * 1024 * 1024
CSV_REQUIRED_COLUMNS = {"store_id", "product_id", "price", "date"}


def _parse_positive_int(raw: Any) -> int | None:
    """Проверяет, что цена — положительное целое число (отклоняет bool, float с дробью, <= 0)."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str):
        s = raw.strip()
        if not s or not s.isdigit():
            return None
        val = int(s)
        return val if val > 0 else None
    return None


def _parse_iso_date(raw: Any) -> datetime | None:
    """Парсит дату или дату-время в формате ISO-8601 и приводит к UTC."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _extract_rows(body: bytes, content_type: str) -> list[dict[str, Any]]:
    """Разбирает тело запроса как JSON или text/csv в единый список словарей."""
    if len(body) > MAX_IMPORT_BYTES:
        raise HTTPException(413, "So'rov hajmi 2 MB dan oshmasligi kerak")
    try:
        text = body.decode("utf-8-sig", errors="strict").strip()
    except UnicodeDecodeError:
        raise HTTPException(400, "So'rov UTF-8 formatida bo'lishi kerak") from None
    if not text:
        raise HTTPException(400, "So'rov tanasi bo'sh")

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    is_csv = ct in ("text/csv", "application/csv", "text/plain") or (ct == "" and not text.startswith("{"))

    if not is_csv:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HTTPException(400, f"JSON formati noto'g'ri: {exc.msg}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
            raise HTTPException(400, "JSON tarkibida 'rows' ro'yxati bo'lishi kerak")
        default_store = payload.get("store_id")
        rows: list[dict[str, Any]] = []
        for item in payload["rows"]:
            if isinstance(item, dict):
                row = dict(item)
                if not row.get("store_id") and default_store is not None:
                    row["store_id"] = default_store
                rows.append(row)
            else:
                rows.append({"_invalid_type": True})
        return rows

    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip() for h in (reader.fieldnames or []) if h}
    if not CSV_REQUIRED_COLUMNS.issubset(headers):
        missing = ", ".join(sorted(CSV_REQUIRED_COLUMNS - headers))
        raise HTTPException(400, f"CSV sarlavhasida ustunlar yetishmayapti: {missing}")

    rows = []
    for raw_row in reader:
        # Пропускаем полностью пустые строки в конце файла.
        if not any((v or "").strip() for v in raw_row.values() if isinstance(v, str)):
            continue
        cleaned = {(k.strip() if k else k): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items()}
        rows.append(cleaned)
    return rows


def validate_import_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Проверяет строки прайс-листа и выявляет повышения цен без изменения состояния D()."""
    if len(rows) > MAX_IMPORT_ROWS:
        raise HTTPException(413, f"Qatorlar soni {MAX_IMPORT_ROWS} tadan oshmasligi kerak")

    d = D()
    known_stores = {s["id"] for s in d["stores"]}
    known_products = {p[0] for p in d["products"]}
    offers = d["offers"]
    all_notices = d["notices"]
    demo_now = d["now"]

    errors: list[dict[str, Any]] = []
    increases: list[dict[str, Any]] = []
    valid_count = 0

    for idx, row in enumerate(rows, start=1):
        if row.get("_invalid_type"):
            errors.append({"row": idx, "message": "Qator obyekt ko'rinishida bo'lishi kerak"})
            continue

        sid = str(row.get("store_id") or "").strip()
        pid = str(row.get("product_id") or "").strip()
        row_errors: list[str] = []

        if not sid or sid not in known_stores:
            row_errors.append(f"Noma'lum do'kon: {sid or 'boʻsh'}")
        if not pid or pid not in known_products:
            row_errors.append(f"Noma'lum tovar: {pid or 'boʻsh'}")

        price = _parse_positive_int(row.get("price"))
        if price is None:
            row_errors.append("Narx musbat butun son bo'lishi kerak")

        dt = _parse_iso_date(row.get("date"))
        if dt is None:
            row_errors.append("Sana ISO formatda bo'lishi kerak (masalan, 2026-12-02)")

        if not row_errors and f"{pid}|{sid}" not in offers:
            row_errors.append(f"Bu do'konda ({sid}) ushbu tovar ({pid}) mavjud emas")

        if row_errors:
            errors.append({"row": idx, "message": "; ".join(row_errors)})
            continue

        valid_count += 1
        current_price = offers[f"{pid}|{sid}"]["prices"][-1]

        # Оцениваем повышение относительно текущей цены с помощью ml.notices.
        detected = N.detect_increases([
            {"ts": demo_now, "price": current_price},
            {"ts": dt, "price": price},
        ])
        if detected:
            inc = detected[0]
            mine = [
                {"id": n["id"], "submitted_at": n["submitted_at"], "effective_at": n["effective_at"],
                 "old_price": n["old"], "new_price": n["new"]}
                for n in all_notices
                if n["kind"] == "PRICE" and n["product_id"] == pid and n["store_id"] == sid
                and n["status"] != "REJECTED"
            ]
            notice_res = N.check_notice(inc, mine)
            increases.append({
                "product_id": pid,
                "old": inc["old"],
                "new": inc["new"],
                "pct": inc["pct"],
                "notice": notice_res["result"],
            })

    return {
        "source": "demo",
        "rows_total": len(rows),
        "rows_valid": valid_count,
        "errors": errors,
        "increases": increases,
    }


@router.post("/import/validate", dependencies=[Depends(require_inspector_auth)])
async def import_validate(request: Request) -> dict[str, Any]:
    """Валидация прайс-листа (JSON или CSV) в режиме проверки без сохранения."""
    body = await request.body()
    rows = _extract_rows(body, request.headers.get("content-type", ""))
    return validate_import_rows(rows)
