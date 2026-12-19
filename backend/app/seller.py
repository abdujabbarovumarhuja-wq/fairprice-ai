"""Do'kon portali (3-platforma): do'kon Excel/CSV yuklaydi, tizim tahlil qiladi va demo bazaga qo'shadi.

Shartnoma: docs/seller-api.md. Qo'shilgan do'kon va takliflar Xaridor (/consumer/*) va Qo'mita (/demo/*) API'larida o'zi ko'rinadi.
Saqlash: SELLER_DATA_DIR/state.json (Docker volume). Server qayta ishga tushsa restore() uni o'qib, do'kon va takliflarni
xotiradagi demo bazaga qayta qo'shadi; sintetik baza o'zi o'zgarmaydi.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import statistics
import tempfile
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from backend.app import consumer, db
from backend.app.demo import D, _D_LOCK, _next_notice_id, _now
from backend.app.feeds import parse_feed
from backend.app.inspector_auth import require_inspector_auth
from demodata import i18n
from ml import notices as N

log = logging.getLogger("fairprice.seller")
router = APIRouter(prefix="/seller", tags=["seller"])

DATA_DIR = Path(os.environ.get("SELLER_DATA_DIR") or Path(__file__).resolve().parents[2] / "backend" / "data" / "seller")
LOCK = RLock()
UPLOADS: dict[str, dict] = {}
SELLERS: dict[str, dict] = {}
CHATS: dict[str, list[dict]] = {}
COMMITS: list[dict] = []
RATE_HITS: dict[tuple[str, str], deque[float]] = {}
MAX_BYTES, MAX_ROWS, MAX_COMMISSION = 2 * 1024 * 1024, 500, 40.0
MAX_UPLOADS, UPLOAD_TTL_S = 100, 1800
RATE_LIMITS = {"upload": 30, "commit": 20, "discount_check": 40, "commission_request": 20, "chat": 60, "draft": 30}
MATCH_MIN = 85
SYNTH = "DEMO MA'LUMOT — sintetik"
SUBCATEGORY_NEW = "Boshqa tovarlar"

_HEADERS = {
    "name": {"nom", "name", "nomi", "tovar", "tovarnomi", "наименование", "название", "товар"},
    "type": {"tur", "type", "kategoriya", "category", "turi", "категория", "тип"},
    "qty": {"soni", "qty", "miqdor", "stock", "qoldiq", "количество", "колво"},
    "price": {"narx", "price", "narxi", "цена"},
    "commission": {"foiz", "commission", "komissiya", "stavka", "комиссия", "ставка", "foizstavkasi"},
}
_CATEGORIES = {
    "food": {"oziqovqat", "oziq", "food", "еда", "продукты", "ovqat"},
    "electronics": {"elektronika", "texnika", "electronics", "техника", "электроника"},
    "medicine": {"dori", "dorivositalari", "dorilar", "medicine", "лекарства", "аптека", "doridarmon"},
}
_STORE_TYPE = {"food": "supermarket", "electronics": "electronics", "medicine": "pharmacy"}
_WORDS = {  # tur ko'rsatilmaganda nomdan taxminiy tur (aniq qoida: kafolatli, tasodifiy emas)
    "electronics": ("telefon", "noutbuk", "televizor", "planshet", "quloqchin", "kolonka", "monitor", "printer", "router",
                    "muzlatkich", "choynak", "dazmol", "konditsioner", "changyutgich", "kompyuter"),
    "medicine": ("tabl", "kaps", "sirop", "vitamin", "paratsetamol", "ibuprofen", "dori", "aspirin", "bint", "shprits", "tomchi"),
}


# ---------- saqlash ----------
def save() -> None:
    """Holatni diskka yozadi (atomik). Xato bo'lsa ishni to'xtatmaydi, faqat jurnalga yozadi."""
    try:
        with LOCK:
            notices = [n for n in D()["notices"] if n.get("seller_request")]
            payload = {"sellers": SELLERS, "chats": CHATS, "commits": COMMITS, "notices": notices}
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=DATA_DIR, delete=False, suffix=".tmp") as tmp:
                json.dump(payload, tmp, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, DATA_DIR / "state.json")
    except Exception:                                    # noqa: BLE001
        log.exception("seller state save failed")


def restore() -> int:
    """Diskdagi holatni o'qib, do'konlarni demo bazaga qayta qo'shadi. Qaytaradi: tiklangan do'konlar soni."""
    path = DATA_DIR / "state.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    with LOCK:
        d = D()
        have = {s["id"] for s in d["stores"]}
        restored = 0
        for c in saved.get("commits", []):
            if c["store_id"] in have:
                continue
            _apply(c["store_id"], c["store_name"], c["entries"], c.get("store_type", "supermarket"))
            COMMITS.append(c)
            restored += 1
        SELLERS.update(saved.get("sellers", {}))
        for sid, msgs in saved.get("chats", {}).items():
            CHATS.setdefault(sid, msgs)
        ids = {n["id"] for n in d["notices"]}
        d["notices"].extend(n for n in saved.get("notices", []) if n["id"] not in ids)
        consumer._index_for.cache_clear()
        return restored


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        first = fwd.split(",", 1)[0].strip()
        if first:
            return first
    return request.client.host if request.client else "local"


def _enforce_rate(bucket: str, request: Request, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    ip = _client_ip(request)
    cap = RATE_LIMITS[bucket]
    with LOCK:
        for old_key in list(RATE_HITS):
            if not RATE_HITS[old_key] or RATE_HITS[old_key][-1] <= now - 60:
                del RATE_HITS[old_key]
        key = (bucket, ip)
        if key not in RATE_HITS and len(RATE_HITS) >= 8192:
            raise HTTPException(429, "rate_limit", headers={"Retry-After": "60"})
        times = RATE_HITS.setdefault(key, deque())
        while times and times[0] <= now - 60:
            times.popleft()
        if len(times) >= cap:
            raise HTTPException(429, "rate_limit", headers={"Retry-After": "60"})
        times.append(now)


def _prune_uploads(now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    expired = [uid for uid, entry in UPLOADS.items() if now - entry.get("at", now) > UPLOAD_TTL_S]
    for uid in expired:
        UPLOADS.pop(uid, None)
    while len(UPLOADS) >= MAX_UPLOADS:
        oldest = min(UPLOADS, key=lambda uid: UPLOADS[uid].get("at", 0.0))
        UPLOADS.pop(oldest, None)


# ---------- yuklash ----------
def _key(text: Any) -> str:
    return re.sub(r"[^\w]+", "", str(text or "").casefold().replace("ʻ", "'").replace("ʼ", "'").replace("‘", "'").replace("’", "'"))


def _read_file(filename: str, raw: bytes) -> list[list[Any]]:
    name = (filename or "").lower()
    try:
        if name.endswith(".xlsx"):
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            try:
                return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
            finally:
                wb.close()
        if name.endswith(".csv"):
            text = raw.decode("utf-8-sig")
            head = text.splitlines()[0] if text.strip() else ""
            delim = max(",;\t", key=head.count)
            return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
    except Exception:                                    # noqa: BLE001
        raise HTTPException(400, "bad_file") from None
    raise HTTPException(400, "bad_file")


_THOUSANDS_COMMA = re.compile(r"^-?\d{1,3}(?:,\d{3})+$")
_THOUSANDS_DOT = re.compile(r"^-?\d{1,3}(?:\.\d{3})+$")


def _number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if isfinite(float(value)) else None
    text = re.sub(r"[^\d,.\-]", "", str(value).replace("\xa0", " ").replace("\u202f", " "))
    if not text:
        return None
    if "," in text and "." in text:
        # Оба разделителя: правый — десятичный, если после него 1–2 цифры; остальные — разделители тысяч.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", "") if _THOUSANDS_COMMA.match(text) else text.replace(",", ".")
    elif "." in text:
        if _THOUSANDS_DOT.match(text):
            text = text.replace(".", "")
    if text.count(".") > 1:
        text = text.replace(".", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if isfinite(number) else None


def _category(label: Any, name: str) -> str | None:
    k = _key(label)
    for code, words in _CATEGORIES.items():
        if k in words:
            return code
    low = name.casefold()
    for code, words in _WORDS.items():
        if any(w in low for w in words):
            return code
    return None


def _catalog() -> list[dict]:
    """Katalog turlari: nomlar (uz/ru/en) va ularning tovarlari."""
    d = D()
    by_base: dict[str, list[str]] = {}
    for p in d["products"]:
        by_base.setdefault(d["product_meta"][p[0]]["base"], []).append(p[0])
    out = []
    for base, pids in by_base.items():
        labels = i18n.BASE.get(base, (base, base, base))
        out.append({"base": base, "labels": [str(x).casefold() for x in {*labels, base}], "pids": pids,
                    "category": d["product_meta"][pids[0]]["category"]})
    return out


def _market(pid: str) -> dict | None:
    prices = [o["prices"][-1] for key, o in D()["offers"].items() if key.startswith(pid + "|")]
    if not prices:
        return None
    return {"median": round(statistics.median(prices)), "min": min(prices), "max": max(prices), "stores": len(prices)}


def _match(name: str, price: float, catalog: list[dict]) -> tuple[dict, float] | None:
    q = name.casefold().replace("ʻ", "'").replace("ʼ", "'").replace("‘", "'").replace("’", "'")
    best, score = None, 0.0
    for item in catalog:
        s = max(
            max(fuzz.ratio(q, label), fuzz.token_sort_ratio(q, label)) if len(label) > 3 else (100.0 if q == label else 0.0)
            for label in item["labels"]
        )
        if s > score or (s == score and best and len(item["base"]) < len(best["base"])):
            best, score = item, s
    if not best or score < MATCH_MIN:
        return None
    pid = min(best["pids"], key=lambda p: abs(price - ((_market(p) or {"median": price})["median"])))
    return {"product_id": pid, "base": best["base"], "category": best["category"]}, round(score / 100, 2)


def _texts(lang: str) -> dict[str, str]:
    return {
        "uz": {"summary": "{ok} ta qatordan {matched} tasi katalogdagi tovarga mos tushdi, {new} tasi yangi tovar, {bad} tasida xato.",
               "high": "{name}: narx bozor medianasidan {pct}% yuqori", "low": "{name}: narx bozor medianasidan {pct}% past"},
        "ru": {"summary": "Из {ok} строк {matched} совпали с каталогом, {new} новых товаров, ошибок: {bad}.",
               "high": "{name}: цена выше медианы рынка на {pct}%", "low": "{name}: цена ниже медианы рынка на {pct}%"},
        "en": {"summary": "Of {ok} rows, {matched} matched the catalogue, {new} are new products, {bad} have errors.",
               "high": "{name}: price is {pct}% above the market median", "low": "{name}: price is {pct}% below the market median"},
    }[lang if lang in ("uz", "ru", "en") else "uz"]


def _analysis(lang: str, rows: list[dict]) -> dict:
    t = _texts(lang)
    ok = [r for r in rows if r["status"] != "invalid"]
    facts = {"ok": len(ok), "matched": sum(r["status"] == "matched" for r in ok),
             "new": sum(r["status"] == "new" for r in ok), "bad": len(rows) - len(ok)}
    warnings = []
    for r in ok:
        flag, m = r["price_flag"], r["market"]
        if flag in ("high", "low") and m:
            warnings.append(t[flag].format(name=r["name"], pct=abs(round((r["price"] / m["median"] - 1) * 100))))
    # Xulosa jadval bilan aynan mos kelishi shart: shuning uchun matn faqat hisoblangan raqamlardan yig'iladi (Gemini emas).
    text, mode = t["summary"].format(**facts), "simple"
    return {"mode": mode, "text": text, "warnings": warnings[:20]}


class CommitIn(BaseModel):
    upload_id: str = Field(max_length=40)


class RequestIn(BaseModel):
    store_id: str = Field(max_length=16)
    new_pct: float
    reason: str = Field(min_length=5, max_length=300)


class ChatIn(BaseModel):
    from_: Literal["seller", "inspector"] = Field(alias="from")
    text: str = Field(min_length=1, max_length=500)


@router.get("/template.csv")
def template() -> Response:
    body = "nom,tur,soni,narx,foiz\nSut,oziq-ovqat,40,6100,11\nTelefon,elektronika,5,3300000,11\nParatsetamol,dori,120,6200,11\n"
    return Response(body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="fairprice_namuna.csv"'})


@router.post("/upload")
async def upload(request: Request, file: UploadFile = File(...), store_name: str = Form(...), lang: str = Form("uz")) -> dict:
    _enforce_rate("upload", request)
    name = store_name.strip()
    if not 2 <= len(name) <= 40 or any(ch in name for ch in "<>") or any(ord(ch) < 32 for ch in name):
        raise HTTPException(422, "store_name")  # HTML/boshqaruv belgilari: do'kon nomi vitrina va panelda ko'rsatiladi
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(400, "too_large")
    grid = [r for r in _read_file(file.filename or "", raw) if any(str(c or "").strip() for c in r)]
    if len(grid) < 2:
        raise HTTPException(400, "bad_file")
    if len(grid) - 1 > MAX_ROWS:
        raise HTTPException(400, "too_many_rows")
    cols: dict[str, int] = {}
    for i, h in enumerate(grid[0]):
        for field, names in _HEADERS.items():
            if _key(h) in names and field not in cols:
                cols[field] = i
    missing = [c for c in ("name", "price") if c not in cols]
    if missing:
        raise HTTPException(400, detail={"error": "missing_columns", "columns": missing})
    catalog, rows, seen, rates = _catalog(), [], set(), []
    for line, r in enumerate(grid[1:], start=2):
        def cell(f: str) -> Any:
            return r[cols[f]] if f in cols and cols[f] < len(r) else None

        item = {"line": line, "name": str(cell("name") or "").strip()[:120], "category": None, "qty": None, "price": None,
                "status": "invalid", "match": None, "market": None, "price_flag": None, "error": None}
        price, qty, rate = _number(cell("price")), _number(cell("qty")), _number(cell("commission"))
        if not item["name"]:
            item["error"] = "Nom bo'sh"
        elif price is None or price <= 0:
            item["error"] = "Narx noto'g'ri"
        elif str(cell("qty") or "").strip() and qty is None:
            item["error"] = "Soni son bo'lishi kerak"
        elif str(cell("commission") or "").strip() and rate is None:
            item["error"] = "Foiz son bo'lishi kerak"
        elif qty is not None and (qty < 0 or qty != int(qty)):
            item["error"] = "Soni butun son (≥ 0) bo'lishi kerak"
        elif rate is not None and not 0 <= rate <= MAX_COMMISSION:
            item["error"] = f"Foiz 0–{int(MAX_COMMISSION)} oralig'ida bo'lishi kerak"
        if item["error"] is None:
            item["price"], item["qty"] = int(round(price)), int(qty or 0)
            matched = _match(item["name"], price, catalog)
            if matched:
                info, conf = matched
                if info["product_id"] in seen:
                    item["error"] = "Takroriy tovar"
                else:
                    seen.add(info["product_id"])
                    p = next(p for p in D()["products"] if p[0] == info["product_id"])
                    item.update(status="matched", category=info["category"], market=_market(info["product_id"]),
                                match={"product_id": info["product_id"], "name": info["base"], "pack": p[2], "confidence": conf})
            else:
                item.update(status="new", category=_category(cell("type"), item["name"]) or "food")
            if item["error"] is None and item["market"]:
                ratio = item["price"] / item["market"]["median"]
                item["price_flag"] = "high" if ratio >= 1.25 else "low" if ratio <= 0.7 else "ok"
            if item["error"] is None and rate is not None:
                rates.append(rate)
        if item["error"]:
            item.update(status="invalid", match=None, market=None, price_flag=None)
        rows.append(item)
    ok = [r for r in rows if r["status"] != "invalid"]
    uid = "u_" + uuid.uuid4().hex[:8]
    result = {"upload_id": uid, "store_name": name, "rows_total": len(rows), "rows_ok": len(ok), "rows_failed": len(rows) - len(ok),
              "commission_pct": round(statistics.median(rates), 1) if rates else None, "rows": rows,
              "ai": _analysis(lang, rows), "synthetic": True, "source": "demo", "note": SYNTH}
    with LOCK:
        _prune_uploads()
        UPLOADS[uid] = {"result": result, "committed": False, "at": time.monotonic()}
    return result


# ---------- bazaga qo'shish ----------
def _ensure_names(base: str) -> None:
    i18n.BASE.setdefault(base, (base, base, base))
    i18n.SUBCATEGORY.setdefault(SUBCATEGORY_NEW, (SUBCATEGORY_NEW, "Прочие товары", "Other goods"))


def _apply(sid: str, name: str, entries: list[dict], store_type: str) -> None:
    """Do'kon, (yangi) tovarlar va takliflarni xotiradagi demo bazaga qo'shadi. Qayta chaqirilganda ham bir xil natija."""
    d = D()
    d["stores"].append({"id": sid, "name": name, "factor": 1.0, "type": store_type, "city": "Toshkent", "rating": 4.0})
    known = {p[0] for p in d["products"]}
    for e in entries:
        pid = e["pid"]
        if e.get("new") and pid not in known:
            _ensure_names(e["base"])
            d["products"].append((pid, e["base"], "1 dona", "dona", 1, e["price"], SUBCATEGORY_NEW))
            d["product_meta"][pid] = {"category": e["category"], "brand": "", "base": e["base"], "quality_score": 60}
            known.add(pid)
        qty = e["qty"]
        d["offers"][f"{pid}|{sid}"] = {
            "prices": [e["price"]] * 61, "old_price": None, "product_id": pid, "store_id": sid, "rating": 4.0,
            "installment": None, "stock_left": qty, "in_carts": 0,
            "counters": {"stock": [qty] * 19, "carts": [0] * 19, "step_hours": 4},
            "verdict": {"status": "NO_DISCOUNT", "reasons": [], "coverage": None}}
    consumer._index_for.cache_clear()


@router.post("/commit")
def commit(body: CommitIn, request: Request) -> dict:
    _enforce_rate("commit", request)
    with LOCK:
        up = UPLOADS.get(body.upload_id)
        if not up:
            raise HTTPException(404, "upload_not_found")
        if up["committed"]:
            raise HTTPException(409, "already_committed")
        res, d = up["result"], D()
        ok = [r for r in res["rows"] if r["status"] != "invalid"]
        if not ok:
            raise HTTPException(400, "nothing_to_add")
        n = max(int(s["id"][1:]) for s in d["stores"] if s["id"][1:].isdigit()) + 1
        sid = f"s{n:02d}"
        new_no = len([p for p in d["products"] if p[0].startswith("u")])
        entries = []
        for r in ok:
            if r["status"] == "matched":
                entries.append({"pid": r["match"]["product_id"], "price": r["price"], "qty": r["qty"], "new": False})
            else:
                new_no += 1
                entries.append({"pid": f"u{new_no:04d}", "base": r["name"][:1].upper() + r["name"][1:], "category": r["category"],
                                "price": r["price"], "qty": r["qty"], "new": True})
        kinds = [r["category"] for r in ok]
        store_type = _STORE_TYPE[max(set(kinds), key=kinds.count)]
        _apply(sid, res["store_name"], entries, store_type)
        up["committed"] = True
        COMMITS.append({"store_id": sid, "store_name": res["store_name"], "store_type": store_type, "entries": entries})
        commission_pct = res["commission_pct"] if res["commission_pct"] is not None else 10.0
        SELLERS[sid] = {"store_id": sid, "store_name": res["store_name"], "commission_pct": commission_pct,
                        "offers": len(ok), "created_at": d["now"]}
        CHATS[sid] = []
        store_token = db.issue_seller_token(sid)
        save()
        return {"store_id": sid, "store_name": res["store_name"], "offers_added": len(ok),
                "products_added": sum(1 for e in entries if e["new"]), "commission_pct": SELLERS[sid]["commission_pct"],
                "store_token": store_token, "visible_in": ["/app/", "/regulator/"], "source": "demo"}


@router.get("/stores")
def stores() -> list[dict]:
    with LOCK:
        return list(SELLERS.values())


@router.post("/commission-request")
def commission_request(body: RequestIn, request: Request) -> dict:
    _enforce_rate("commission_request", request)
    with LOCK:
        seller = SELLERS.get(body.store_id)
        if not seller:
            raise HTTPException(404, "store_not_found")
        if not isfinite(body.new_pct) or not seller["commission_pct"] < body.new_pct <= MAX_COMMISSION:
            raise HTTPException(400, "invalid_pct")
        d = D()
        eff = (_now() + timedelta(hours=N.NOTICE_MIN_HOURS)).astimezone(timezone.utc)
        rec = N.recommend("COMMISSION_JUMP") if N.commission_jump(seller["commission_pct"], body.new_pct) else N.recommend("PENDING")
        with _D_LOCK:
            n = {"id": _next_notice_id(d), "kind": "COMMISSION", "store_id": body.store_id, "store_name": seller["store_name"],
                 "sender_type": "seller", "synthetic_scenario": False, "category": "Do'kon komissiyasi", "product_id": None,
                 "product_name": None, "old": seller["commission_pct"], "new": body.new_pct, "unit": "%", "reason": body.reason.strip(),
                 "submitted_at": d["now"], "effective_at": eff.isoformat().replace("+00:00", "Z"), "status": "PENDING",
                 "recommendation": rec, "source": "demo", "seller_request": True}
            d["notices"].append(n)
        CHATS.setdefault(body.store_id, []).append(
            _message("seller", f"Komissiya so'rovi: {seller['commission_pct']}% → {body.new_pct}%. Sabab: {n['reason']}"))
        save()
        return {"request_id": "r_" + uuid.uuid4().hex[:8], "status": "PENDING", "effective_at": n["effective_at"],
                "notice_id": n["id"], "source": "demo"}


def _message(sender: str, text: str) -> dict:
    return {"id": "m_" + uuid.uuid4().hex[:8], "from": sender, "text": text.strip(),
            "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}


@router.get("/chat/{store_id}")
def chat_get(store_id: str) -> dict:
    with LOCK:
        if store_id not in SELLERS:
            raise HTTPException(404, "store_not_found")
        return {"store_id": store_id, "messages": list(CHATS.get(store_id, [])), "source": "demo"}


@router.post("/chat/{store_id}")
def chat_post(store_id: str, body: ChatIn, request: Request, response: Response) -> dict:
    if body.from_ == "inspector":
        require_inspector_auth(request, response)
    _enforce_rate("chat", request)
    with LOCK:
        if store_id not in SELLERS:
            raise HTTPException(404, "store_not_found")
        if not body.text.strip():
            raise HTTPException(422, "empty")
        msg = _message(body.from_, body.text)
        CHATS.setdefault(store_id, []).append(msg)
        if len(CHATS[store_id]) > 200:
            del CHATS[store_id][:-200]
        save()
        return msg


# ---------- takliflar ro'yxati va chegirmani oldindan tekshirish ----------
class DiscountIn(BaseModel):
    store_id: str = Field(max_length=16)
    product_id: str = Field(max_length=16)
    old_price: int = Field(gt=0, le=10**9)
    new_price: int = Field(gt=0, le=10**9)
    lang: str = "uz"


def _product_row(pid: str) -> tuple:
    return next(p for p in D()["products"] if p[0] == pid)


@router.get("/stores/{store_id}/offers")
def store_offers(store_id: str) -> list[dict]:
    d = D()
    if not any(s["id"] == store_id for s in d["stores"]):
        raise HTTPException(404, "store_not_found")
    out = []
    for key, o in d["offers"].items():
        pid, sid = key.split("|")
        if sid == store_id:
            p = _product_row(pid)
            out.append({"product_id": pid, "name": i18n.BASE.get(d["product_meta"][pid]["base"], (p[1],) * 3)[0], "pack": p[2],
                        "price": o["prices"][-1], "market": _market(pid)})
    return sorted(out, key=lambda r: (r["name"], r["pack"]))


def _discount_text(lang: str, f: dict) -> str:
    lang = lang if lang in ("uz", "ru", "en") else "uz"
    if f["verdict"] == "no_discount":
        return {"uz": "Yangi narx eski narxdan past emas, bu chegirma emas.",
                "ru": "Новая цена не ниже старой, это не скидка.",
                "en": "The new price is not below the old price, so this is not a discount."}[lang]
    if f["verdict"] == "ok":
        return {"uz": "Eski narx {min_30d} so'm oxirgi 30 kundagi eng past narxdan baland emas: {shown}% chegirma qonuniy.",
                "ru": "Старая цена не выше минимальной за 30 дней ({min_30d} сум): скидка {shown}% допустима.",
                "en": "The old price is not above the 30-day minimum ({min_30d} UZS): a {shown}% discount is allowed."}[lang].format(**f)
    return {"uz": "Eski narx {old_price} so'm oxirgi 30 kundagi eng past narxdan ({min_30d} so'm) baland: bunday chegirma soxta hisoblanadi. "
                  "Eski narx sifatida {min_30d} so'mni ko'rsating, qonuniy chegirma {legit}% bo'ladi.",
            "ru": "Старая цена {old_price} сум выше минимальной за 30 дней ({min_30d} сум): такая скидка считается ложной. "
                  "Укажите старую цену {min_30d} сум, законная скидка составит {legit}%.",
            "en": "The old price {old_price} UZS is above the 30-day minimum ({min_30d} UZS): this discount would count as fake. "
                  "Use {min_30d} UZS as the old price; the lawful discount is then {legit}%."}[lang].format(**f)


@router.post("/discount-check")
def discount_check(body: DiscountIn, request: Request) -> dict:
    _enforce_rate("discount_check", request)
    d = D()
    if not any(s["id"] == body.store_id for s in d["stores"]):
        raise HTTPException(404, "store_not_found")
    offer = d["offers"].get(f"{body.product_id}|{body.store_id}")
    if not offer:
        raise HTTPException(404, "offer_not_found")
    min30 = min(offer["prices"][-60:])               # 30 kun = 60 ta o'lchov (12 soatlik qadam)
    verdict = "no_discount" if body.new_price >= body.old_price else ("ok" if body.old_price <= min30 else "fake")
    shown = round((body.old_price - body.new_price) / body.old_price * 100, 1) if body.new_price < body.old_price else 0.0
    legit = round(max(0.0, (min30 - body.new_price) / min30 * 100), 1)
    facts = {"verdict": verdict, "old_price": body.old_price, "new_price": body.new_price, "min_30d": min30,
             "shown": shown, "legit": legit}
    text, mode = _discount_text(body.lang, facts), "simple"
    try:
        from backend.app.assistant import client
        from ml.llm import narrative
        value, source, _ = narrative(client(), facts, body.lang if body.lang in ("uz", "ru", "en") else "uz", text,
                                     "Explain in 1-2 short sentences whether this planned discount satisfies the rule that the price "
                                     "before a discount must equal the lowest price of the last 30 days. Use only the given numbers.")
        if source == "gemini":
            text, mode = value, "gemini"
    except Exception:                                   # noqa: BLE001
        pass
    p = _product_row(body.product_id)
    return {"verdict": verdict, "product": {"id": body.product_id, "name": i18n.BASE.get(d["product_meta"][body.product_id]["base"], (p[1],) * 3)[0], "pack": p[2]},
            "current_price": offer["prices"][-1], "min_30d": min30, "old_price": body.old_price, "new_price": body.new_price,
            "shown_discount_pct": shown, "legit_discount_pct": legit, "recommended_old_price": min30,
            "market": _market(body.product_id), "text": text, "ai_mode": mode, "source": "demo"}


# ---------- inspektor uchun AI javob loyihasi ----------
class DraftIn(BaseModel):
    lang: str = "uz"


@router.post("/chat/{store_id}/draft", dependencies=[Depends(require_inspector_auth)])
def chat_draft(store_id: str, request: Request, body: DraftIn | None = None) -> dict:
    _enforce_rate("draft", request)
    lang = (body.lang if body else "uz") if (body and body.lang in ("uz", "ru", "en")) else "uz"
    with LOCK:
        seller = SELLERS.get(store_id)
        if not seller:
            raise HTTPException(404, "store_not_found")
        d = D()
        req = next((n for n in reversed(d["notices"]) if n.get("seller_request") and n["store_id"] == store_id), None)
        peers = [{"name": m["name"], "rate": (d["commission_history"].get(m["id"]) or [{}])[-1].get("rate")} for m in d["marketplaces"]]
        peers = [p for p in peers if p["rate"] is not None]
    facts: dict[str, Any] = {}
    if req:
        facts = {"old_pct": req["old"], "new_pct": req["new"], "jump_pp": round(req["new"] - req["old"], 1),
                 "reason": req["reason"], "peers": peers}
    fallback = {
        "uz": ("Komissiyani {old_pct}% dan {new_pct}% ga ({jump_pp} p.p.) oshirish so'rovingiz ko'rib chiqilmoqda. Sabab: {reason}. "
               "Taklif etilgan qoida bo'yicha o'zgarish 48 soatdan keyin kuchga kiradi. Iltimos, xarajatlar oshganini tasdiqlovchi hujjatlarni yuboring."
               if req else "Salom! Iltimos, so'rovingiz bo'yicha qo'shimcha ma'lumot va tasdiqlovchi hujjatlarni yuboring."),
        "ru": ("Ваш запрос на повышение комиссии с {old_pct}% до {new_pct}% ({jump_pp} п.п.) рассматривается. Причина: {reason}. "
               "По предложенному правилу изменение вступит в силу через 48 часов. Пришлите, пожалуйста, документы, подтверждающие рост расходов."
               if req else "Здравствуйте! Пришлите, пожалуйста, дополнительные сведения и подтверждающие документы по вашему запросу."),
        "en": ("Your request to raise the commission from {old_pct}% to {new_pct}% ({jump_pp} pp) is under review. Reason: {reason}. "
               "Under the proposed rule the change takes effect after 48 hours. Please send documents confirming the cost increase."
               if req else "Hello! Please send additional details and supporting documents for your request."),
    }[lang].format(**facts) if facts else {
        "uz": "Salom! Iltimos, so'rovingiz bo'yicha qo'shimcha ma'lumot va tasdiqlovchi hujjatlarni yuboring.",
        "ru": "Здравствуйте! Пришлите, пожалуйста, дополнительные сведения и подтверждающие документы по вашему запросу.",
        "en": "Hello! Please send additional details and supporting documents for your request."}[lang]
    text, mode = fallback, "simple"
    if facts:
        try:
            from backend.app.assistant import UNSAFE, client
            from ml.llm import narrative
            if not UNSAFE.search(str(facts.get("reason", ""))):
                value, source, _ = narrative(client(), {k: v for k, v in facts.items() if k != "reason"} | {"reason": facts["reason"]}, lang, fallback,
                                             "Draft a short polite reply from a market inspector to a store that asks to raise its commission. "
                                             "Mention the requested change, say the review is not a decision, and ask for supporting documents. "
                                             "Use only the given numbers. Do not accuse anyone.")
                if source == "gemini":
                    text, mode = value, "gemini"
        except Exception:                               # noqa: BLE001
            pass
    return {"text": text, "mode": mode, "facts": facts, "source": "demo"}


# ---------- ommaviy chegirma tekshiruvi, feed adapteri, do'kon tokeni va FairPrice Verified nishoni ----------
class BulkDiscountItem(BaseModel):
    product_id: str = Field(max_length=16)
    old_price: int = Field(gt=0, le=10**9)
    new_price: int = Field(gt=0, le=10**9)


class BulkDiscountIn(BaseModel):
    store_id: str = Field(max_length=16)
    items: list[BulkDiscountItem] = Field(min_length=1, max_length=500)
    lang: str = "uz"


@router.post("/discount-check/bulk")
def discount_check_bulk(body: BulkDiscountIn, request: Request) -> dict:
    """500 tagacha rejalashtirilgan chegirmani PKM №75 (30 kunlik minimum) bo'yicha bir zumda tekshiradi."""
    _enforce_rate("discount_check", request)
    d = D()
    if not any(s["id"] == body.store_id for s in d["stores"]):
        raise HTTPException(404, "store_not_found")
    lang = body.lang if body.lang in ("uz", "ru", "en") else "uz"
    rows, counts = [], {"ok": 0, "fake": 0, "no_discount": 0, "missing": 0}
    for item in body.items:
        offer = d["offers"].get(f"{item.product_id}|{body.store_id}")
        if not offer:
            counts["missing"] += 1
            rows.append({"product_id": item.product_id, "verdict": "missing", "error": "offer_not_found"})
            continue
        min30 = min(offer["prices"][-60:])
        verdict = "no_discount" if item.new_price >= item.old_price else ("ok" if item.old_price <= min30 else "fake")
        shown = round((item.old_price - item.new_price) / item.old_price * 100, 1) if item.new_price < item.old_price else 0.0
        legit = round(max(0.0, (min30 - item.new_price) / min30 * 100), 1)
        counts[verdict] += 1
        facts = {"verdict": verdict, "old_price": item.old_price, "new_price": item.new_price,
                 "min_30d": min30, "shown": shown, "legit": legit}
        rows.append({
            "product_id": item.product_id, "verdict": verdict, "min_30d": min30,
            "old_price": item.old_price, "new_price": item.new_price,
            "shown_discount_pct": shown, "legit_discount_pct": legit,
            "recommended_old_price": min30, "text": _discount_text(lang, facts),
        })
    return {"store_id": body.store_id, "total": len(body.items), "summary": counts, "rows": rows, "source": "demo"}


@router.get("/stores/{store_id}/verified")
def store_verified_badge(store_id: str) -> dict:
    """FairPrice Verified halollik nishoni: 30 kun ichida FAKT buzilishsiz va ≥95% toza takliflar."""
    d = D()
    store = next((s for s in d["stores"] if s["id"] == store_id), None)
    if not store:
        raise HTTPException(404, "store_not_found")
    offers = [k for k in d["offers"] if k.endswith("|" + store_id)]
    fact_count, signal_count = 0, 0
    flagged_offers: set[str] = set()
    for v in d["violations"]:
        sids = v["evidence"].get("stores") if v["kind"] == "SYNC_INCREASE" else [v.get("store_id")]
        if store_id not in (sids or []):
            continue
        if v.get("severity") == "FACT":
            fact_count += 1
        else:
            signal_count += 1
        if v.get("product_id"):
            flagged_offers.add(v["product_id"])
    total = len(offers)
    clean_ratio = round((total - len(flagged_offers)) / total, 4) if total else 0.0
    if total >= 1 and fact_count == 0 and clean_ratio >= 0.95:
        tier = "VERIFIED"
    elif fact_count == 0:
        tier = "REVIEW"
    else:
        tier = "FLAGGED"
    return {
        "store_id": store_id, "store_name": store["name"], "tier": tier,
        "verified": tier == "VERIFIED", "offers": total, "clean_ratio": clean_ratio,
        "fact_violations": fact_count, "signal_count": signal_count, "source": "demo",
    }


@router.post("/stores/{store_id}/verify-token")
def verify_store_token(store_id: str, request: Request) -> dict:
    token = request.headers.get("x-store-token") or ""
    if not db.has_seller_token(store_id):
        raise HTTPException(404, "token_not_issued")
    if not db.verify_seller_token(store_id, token):
        raise HTTPException(401, "invalid_store_token")
    return {"store_id": store_id, "valid": True}


@router.post("/feed/preview")
async def feed_preview(request: Request, file: UploadFile = File(...), fmt: str = Form("auto")) -> dict:
    """Standart do'kon feed'larini (YML/XML, JSON, CSV — 1C/Billz/Regos) tekshirib katalogga moslashtiradi."""
    _enforce_rate("upload", request)
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(400, "too_large")
    chosen = fmt.strip().lower()
    if chosen == "auto":
        chosen = Path(file.filename or "").suffix.lstrip(".").lower() or "json"
    try:
        items = parse_feed(chosen, raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(400, f"bad_feed: {exc}") from None
    catalog = _catalog()
    matched = 0
    preview = []
    for it in items:
        m = _match(it["name"], it["price"], catalog)
        if m:
            matched += 1
        preview.append({**it, "match": m[0] if m else None, "confidence": m[1] if m else None})
    return {"format": chosen, "total": len(items), "matched": matched, "new": len(items) - matched,
            "items": preview[:100], "source": "demo"}
