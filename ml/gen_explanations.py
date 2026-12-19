"""Генерация объяснений по трём языкам. Запуск: python -m ml.gen_explanations."""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache

from demodata.generate import build
from ml.llm import DATA, LANGS, Gemini, digest, grounded, narrative_many, read_json, save_json

CACHE = DATA / "explanations.json"
VERSION = 1
REVIEW = {"uz": "Bu tekshirish uchun signal. Dalillarni solishtiring.",
          "ru": "Это сигнал для проверки. Сверьте данные наблюдений.",
          "en": "This is a signal for review. Check the underlying observations."}
TEMPLATES = {
    "FAKE_DISCOUNT": ("Chizilgan narx {claimed_old_price} so‘m, kuzatilgan minimum {pre_discount_min} so‘m.",
                      "Зачёркнутая цена составляет {claimed_old_price} сум, наблюдаемый минимум — {pre_discount_min} сум.",
                      "The crossed-out price is {claimed_old_price} UZS and the observed minimum is {pre_discount_min} UZS."),
    "NO_NOTICE_INCREASE": ("Narx {old_price} so‘mdan {new_price} so‘mga oshgan, mos xabarnoma topilmadi.",
                           "Цена выросла с {old_price} до {new_price} сум без соответствующего уведомления в данных.",
                           "The price rose from {old_price} to {new_price} UZS with no matching notice in the data."),
    "NOTICE_TOO_LATE": ("Narx {increase_pct}% oshgan, xabar {lead_hours} soat oldin berilgan.",
                        "Цена выросла на {increase_pct}%, уведомление поступило за {lead_hours} ч.",
                        "The price rose by {increase_pct}%, with {lead_hours} hours of notice."),
    "SYNC_INCREASE": ("Qayd etilgan do‘konlarda narx o‘sishi {pct_min}% dan {pct_max}% gacha.",
                      "В отмеченных магазинах цены выросли от {pct_min}% до {pct_max}%.",
                      "Across the flagged stores, price increases ranged from {pct_min}% to {pct_max}%."),
    "PRICE_ANOMALY": ("Taklif {price} so‘m, kuzatilgan mediana {median} so‘m.",
                      "Цена предложения — {price} сум при наблюдаемой медиане {median} сум.",
                      "The offer is {price} UZS and the observed median is {median} UZS."),
    "PRICE_GOUGING": ("Taklif narxi boshqa do‘konlar medianasidan {deviation_pct}% yuqori.",
                      "Цена предложения на {deviation_pct}% выше медианы других магазинов.",
                      "The offer price is {deviation_pct}% above the median at other stores."),
    "NO_NOTICE_COMMISSION": ("Komissiya {old}% dan {new}% ga oshgan, mos xabarnoma topilmadi.",
                             "Комиссия выросла с {old}% до {new}% без соответствующего уведомления в данных.",
                             "The commission rose from {old}% to {new}% with no matching notice in the data."),
    "FAKE_SCARCITY": ("Qoldiq ko‘rsatkichi {hours} soat davomida {stock} donada qolgan.",
                      "Указанный остаток оставался на уровне {stock} шт. в течение {hours} ч.",
                      "The displayed stock stayed at {stock} units for {hours} hours."),
    "INSTALLMENT_MARKUP": ("Muddatli to‘lov jami {total} so‘m, naqd narx {price} so‘m.",
                           "Общая сумма в рассрочку — {total} сум, цена при разовой оплате — {price} сум.",
                           "The installment total is {total} UZS and the single-payment price is {price} UZS."),
}


def fallback(v, lang):
    tail = REVIEW[lang]
    ev = v.get("evidence") or {}
    if v.get("kind") == "NOTICE_TOO_LATE" and ev.get("old") is not None and ev.get("new") is not None and ev.get("increase_pct") is None:
        tpl = (
            "Komissiya {old}% dan {new}% ga oshgan, xabar {lead_hours} soat oldin berilgan.",
            "Комиссия выросла с {old}% до {new}%, уведомление поступило за {lead_hours} ч.",
            "The commission rose from {old}% to {new}%, with {lead_hours} hours of notice.",
        )[LANGS.index(lang)]
        try:
            return tpl.format(**ev) + " " + tail
        except (KeyError, TypeError, ValueError):
            return tail
    try:
        first = TEMPLATES[v["kind"]][LANGS.index(lang)].format(**ev)
    except (KeyError, TypeError, ValueError):
        return tail
    return first + " " + tail


def prompt_facts(v):
    return {"kind": v["kind"], "store": v.get("store_name"), "product": v.get("product_name"),
            "evidence": v.get("evidence", {}), "recommendation": v.get("recommendation")}


def permitted(v):
    return {k: x for k, x in v.get("evidence", {}).items()
            if type(x) in (int, float) or (isinstance(x, str) and ("T" in x and x.endswith("Z")))}


def input_hash(v):
    return digest([VERSION, prompt_facts(v)])


def valid(entry, v, expected=None):
    return (isinstance(entry, dict) and entry.get("source") in ("gemini", "template")
            and entry.get("hash") == (expected or input_hash(v)) and entry.get("evidence_hash") == digest(v["evidence"])
            and grounded(entry.get("text"), permitted(v)))


@lru_cache(maxsize=2)
def _load_cache(path, stamp):
    return read_json(path)


def entry_for(v, lang, path=None):
    path = path or CACHE
    try:
        stat = path.stat()
    except OSError:
        return None
    entry = _load_cache(path, (stat.st_ino, stat.st_mtime_ns)).get(v["id"] + "|" + lang)
    return entry if valid(entry, v) else None


def explanations(v):
    return {lang: (entry_for(v, lang) or {}).get("text") or fallback(v, lang) for lang in LANGS}


def generate(rows, client, path=CACHE, retry_templates=False, progress=False):
    cache, counts = read_json(path), Counter(generated=0, rejected=0, error=0, unavailable=0, skipped=0)
    keep, pending = {}, []
    for v in rows:
        for lang in LANGS:
            key = v["id"] + "|" + lang
            item = cache.get(key)
            if valid(item, v) and not (retry_templates and item["source"] == "template"):
                counts["skipped"] += 1
                keep[key] = item
            else:
                pending.append((key, v, lang))
    for offset in range(0, len(pending), 12):
        batch = pending[offset:offset + 12]
        requests = [{"facts": prompt_facts(v), "lang": lang, "fallback": fallback(v, lang),
                     "numeric_facts": permitted(v),
                     "task": "Write two or three short sentences about the observation and what to check. "
                             "Use numbers only from evidence, not names, recommendations or identifiers."}
                    for _, v, lang in batch]
        for (key, v, _), (text, source, status) in zip(batch, narrative_many(client, requests)):
            counts[status] += 1
            keep[key] = {"hash": input_hash(v), "evidence_hash": digest(v["evidence"]),
                         "text": text, "source": source}
        save_json(path, {**cache, **keep})
        if progress:
            print(f"{len(keep)}/{len(rows) * len(LANGS)}", dict(counts), flush=True)
    if keep != read_json(path):
        save_json(path, keep)
    return counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--retry-templates", action="store_true", help="Повторно запросить записи с шаблонами")
    args = ap.parse_args()
    client = Gemini(max_wait=65)
    try:
        print(dict(generate(build()["violations"], client, retry_templates=args.retry_templates, progress=True)))
    finally:
        client.close()
