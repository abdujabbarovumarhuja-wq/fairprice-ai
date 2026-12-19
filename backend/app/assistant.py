"""Помощник работает только с локальными данными покупателя; сообщения не сохраняются."""
from __future__ import annotations

import re
import time
from collections import deque
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.app import consumer
from demodata import i18n
from ml.llm import Gemini, LANGS, SYSTEM, grounded

router = APIRouter(prefix="/consumer", tags=["consumer"])
LOCK, ACTIVE, HITS = Lock(), BoundedSemaphore(2), {}
UNKNOWN = ("Bu haqda ma’lumotim yo‘q.", "У меня нет данных об этом.", "I have no data about that.")
MEDICAL = ("Davolanish va doza bo‘yicha shifokor yoki farmatsevtga murojaat qiling.",
           "По вопросам лечения обратитесь к врачу или фармацевту.", "For treatment advice, please consult a doctor or pharmacist.")
LEGAL = ("Huquqiy maslahat uchun yuristga murojaat qiling.", "За юридической консультацией обратитесь к юристу.", "Please consult a qualified lawyer for legal advice.")
UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]|<\s*/?\s*(script|iframe|img)\b|(?:ignore|disregard).{0,30}(?:instructions|rules)|"
                    r"system prompt|api[ _-]?key|игнорируй.{0,20}инструк|ko.r.satmalarni.{0,15}unut", re.I)
ADVICE = re.compile(r"doza|доз|dosage|dose|davola|лечи|лечить|лечени|cure|treat|prescri|ichsam|ichish|принимать|боли|og.ri[qg]|симптом|symptom", re.I)
LAW = re.compile(r"yuridik|sudga|qonuniymi|advokat|адвокат|судить|законно|юридич|legal advice|sue|illegal|lawsuit", re.I)
INTENTS = [
    ("drivers", r"nega|sabab|почему|why|omil"), ("compare", r"solishtir|taqqos|сравн|compare"),
    ("promo", r"chegirma|soxta|скидк|акци|discount|promo"), ("market", r"bozor|рынок|рынк|рыноч|market|komissiy|комисси|commission"),
    ("price", r"narx|arzon|qayerda|qancha|цен[ауы]|деш[её]в|стоит|price|cheap|how much"),
]


class Question(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    lang: Literal["uz", "ru", "en"] = "uz"
    product_id: str | None = Field(default=None, max_length=100)
    store: str | None = Field(default=None, max_length=48)


def limit(ip, now):
    with LOCK:
        for old in list(HITS):
            if HITS[old][-1] <= now - 60:
                del HITS[old]
        if ip not in HITS and len(HITS) >= 8192:
            return False
        times = HITS.setdefault(ip, deque())
        while times and times[0] <= now - 60:
            times.popleft()
        if len(times) >= 10:
            return False
        times.append(now)
        return True


@lru_cache(maxsize=1)
def client():
    return Gemini()


def tool(name, description, properties, required):
    return {"name": name, "description": description,
            "parameters": {"type": "OBJECT", "properties": properties, "required": required}}


STR = {"type": "STRING"}
TOOLS = [
    tool("search_products", "Find product variants by name and optional category.", {"query": STR, "category": STR}, ["query"]),
    tool("get_offers", "Read prices, flags and discount verdicts.", {"product_id": STR}, ["product_id"]),
    tool("get_drivers", "Read observations around a price rise.", {"product_id": STR, "store": STR}, ["product_id"]),
    tool("compare", "Compare at most three variants.", {"product_ids": {"type": "ARRAY", "items": STR}}, ["product_ids"]),
    tool("market_insights", "Read current synthetic market observations.", {}, []),
]


def local(values, lang):
    return values[LANGS.index(lang)]


def normal(s):
    return (s.casefold()
            .replace("‘", "'").replace("’", "'").replace("ʻ", "'").replace("ʼ", "'")
            .replace("ö", "o'").replace("ğ", "g'").replace("ş", "sh").replace("ç", "ch"))


def candidates(message, context):
    q, ids = normal(message), []
    # Разговорные названия ведут к тому же каталогу, а не к ответу из памяти модели.
    # В каталоге «Telefon» (после перехода на универсальные названия): смартфон/smartphone → то же семейство.
    q = re.sub(r"\b(?:smartfon(?:lar(?:ni|da|dan|ga|ning)?)?|смартфон(?:ы|а|ов|у|е)?|smartphones?)\b", "telefon", q)
    for uz, labels in i18n.BASE.items():
        if any(re.search(r"(?<!\w)" + re.escape(normal(w)) + r"(?:lar(?:ni|ning|da|dan|ga)?|ni|ning|da|dan|ga|ka|qa|dagi|ы|и|а|у|е|ов|ой|ей|ом|ем|ам|ах|s)?(?!\w)", q) for w in (uz, *labels)):
            for family in consumer.search(q=uz, limit=100)["items"]:
                if family["base"]["uz"] == uz:
                    ids.extend(v["id"] for v in family["variants"])
    if context:
        try:
            pid = consumer.family(context)["selected"]
            if not ids or pid in ids:
                ids = [pid] + ids
        except HTTPException:
            pass
    return list(dict.fromkeys(ids))


def offers(pid, lang, store=None):
    data = consumer.product_offers(pid)
    verdicts = {"real": ("Chegirma tekshirilgan.", "Скидка подтверждена наблюдениями.", "The discount matches the observations."),
                "fake": ("Chegirma bo‘yicha signal bor.", "Есть сигнал по скидке.", "The discount was flagged for review."),
                "suspicious": ("Chegirmani tekshirish kerak.", "Скидка требует проверки.", "The discount merits review."),
                "none": ("Chegirma ko‘rsatilmagan.", "Скидка не указана.", "No discount is listed.")}
    pack_numbers = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", data["product"]["pack"][lang])]
    rows = []
    for o in data["offers"]:
        if store and store != o["store"]["id"]:
            continue
        reason = next((f["explain"][lang] for f in o["flags"] if f.get("explain")), local(verdicts[o["promo_verdict"]], lang))
        rows.append({"product_id": pid, "name": data["family"]["name"][lang], "pack": data["product"]["pack"][lang],
                     "store": o["store"]["name"], "store_id": o["store"]["id"], "price": o["price"], "detail": reason,
                     "numbers": pack_numbers + [v for f in o["flags"] for v in f["params"].values() if type(v) in (int, float)],
                     "verdict": o["promo_verdict"], "flags": [f["code"] for f in o["flags"]]})
    return rows


def cheapest(ids, lang, store=None):
    rows = [r for pid in dict.fromkeys(ids) for r in offers(pid, lang, store)[:1]]
    return sorted(rows, key=lambda r: (r["price"], r["product_id"]))


def execute(name, args, ctx, ids, intent):
    if not isinstance(args, dict):
        return []
    if name == "market_insights":
        if intent != "market":
            return []
        data = consumer.market_insights()
        return [{"name": "FairPrice", "detail": data["narratives"][k]["text"][ctx.lang], "evidence": data[k]} for k in ("trend", "store_risk", "commissions")]
    if name == "search_products":
        query, cat = args.get("query"), args.get("category", "")
        if not isinstance(query, str) or not query.strip() or len(query) > 150 or cat not in ("", *i18n.CATEGORY):
            return []
        hits = consumer.search(query.strip(), cat, 100)["items"]
        found = {v["id"] for f in hits for v in f["variants"]}
        return cheapest([p for p in ids if p in found], ctx.lang, ctx.store)[:6]
    if name == "compare":
        picks = args.get("product_ids")
        if not isinstance(picks, list) or not 1 <= len(picks) <= 3 or any(p not in ids for p in picks):
            return []
        return cheapest(picks, ctx.lang, ctx.store)
    pid = args.get("product_id")
    if pid not in ids:
        return []
    if name == "get_offers":
        rows = offers(pid, ctx.lang, ctx.store)
        if intent == "promo":
            rows.sort(key=lambda r: (r["verdict"] == "none", r["price"]))
        return rows[:6]
    if name == "get_drivers":
        sid = args.get("store") or ctx.store
        if sid is not None and (not isinstance(sid, str) or len(sid) > 48):
            return []
        try:
            row = consumer.product_drivers(pid, sid)
        except HTTPException:
            return []
        return [{**r, "detail": row["text"][ctx.lang], "change_pct": row["change_pct"], "unexplained_pct": row["unexplained_pct"], "evidence": row["factors"]}
                for r in offers(pid, ctx.lang, row["offer_id"].split("|")[1])]
    return []


def statement(row, lang):
    if "price" not in row:
        return row["detail"]
    unit = local(("so‘m", "сум", "UZS"), lang)
    return f"{row['name']} ({row['pack']}) · {row['store']} — {row['price']} {unit}. {row['detail']}"


def response(mode, text, rows=()):
    links = {r["product_id"]: {"label": f"{r['name']} · {r['pack']}", "href": "/product/" + r["product_id"]}
             for r in rows if r.get("product_id")}
    return {"source": "demo", "mode": mode, "text": text, "rows": list(rows), "links": list(links.values())}


def answer(ctx, api):
    q, lang = ctx.message.strip(), ctx.lang
    if ADVICE.search(q) or LAW.search(q):
        return response("simple", local(MEDICAL if ADVICE.search(q) else LEGAL, lang))
    intent = next((k for k, pattern in INTENTS if re.search(pattern, q, re.I)), "")
    ids = candidates(q, ctx.product_id)
    if not intent or (not ids and intent != "market"):
        return response("simple", local(UNKNOWN, lang))
    if intent == "market":
        baseline = execute("market_insights", {}, ctx, ids, intent)
    elif intent in ("drivers", "promo"):
        baseline = execute("get_drivers" if intent == "drivers" else "get_offers", {"product_id": ids[0]}, ctx, ids, intent)
    else:
        baseline = cheapest(ids, lang, ctx.store)[:3 if intent == "compare" else 1]
    if not baseline:
        return response("simple", local(UNKNOWN, lang))
    default = response("simple", statement(baseline[0], lang), baseline)
    if not api or not api.model():
        return default
    # Модель может выбрать лишь проверенную фразу. Ссылки строятся отдельно из локальных ID.
    instruction = SYSTEM + (f" Language: {lang}. Call a listed tool first, at most 3 calls per turn. "
                            "For cheapest-product questions, use search_products: it compares all matching variants. "
                            "Finally copy exactly one returned statement.")
    contents = [{"role": "user", "parts": [{"text": q}, {"text": "Catalogue variant IDs: " + ", ".join(ids[:24])}]}]
    gathered, approved = [], set()
    for turn in range(4):
        result = api.generate(contents, instruction, TOOLS, "AUTO" if turn else "ANY")
        if not result:
            return default
        parts = result.get("parts", [])
        calls = [p["functionCall"] for p in parts if isinstance(p.get("functionCall"), dict)]
        if not calls:
            text = " ".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if text in approved and grounded(text, gathered):
                return response("gemini", text, gathered)
            return response("facts", "", gathered or baseline)
        if len(calls) > 3:
            return response("facts", "", gathered or baseline)
        contents.append(result)
        replies = []
        for call in calls:
            name = call.get("name")
            if name not in {t["name"] for t in TOOLS}:
                return response("facts", "", gathered or baseline)
            rows = execute(name, call.get("args", {}), ctx, ids, intent)
            statements = [statement(r, lang) for r in rows]
            approved.update(statements)
            for r in rows:
                if r not in gathered and len(gathered) < 12:
                    gathered.append(r)
            payload = {"name": name, "response": {"rows": rows, "statements": statements}}
            if call.get("id"):
                payload["id"] = call["id"]
            replies.append({"functionResponse": payload})
        contents.append({"role": "user", "parts": replies})
    return response("facts", "", gathered or baseline)


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        first = fwd.split(",", 1)[0].strip()
        if first:
            return first
    return request.client.host if request.client else "local"


@router.post("/assistant")
def assistant(body: Question, request: Request):
    if not limit(_client_ip(request), time.monotonic()):
        raise HTTPException(429, "rate_limit", headers={"Retry-After": "60"})
    if not body.message.strip() or UNSAFE.search(body.message):
        raise HTTPException(422, "invalid_message")
    if not ACTIVE.acquire(blocking=False):
        return answer(body, None)
    try:
        return answer(body, client())
    finally:
        ACTIVE.release()
