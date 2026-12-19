"""Расчёт индексов на сопоставимых фасовках, долей сигналов и динамики фиксированной корзины."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
from functools import lru_cache
from statistics import mean, median

from demodata.generate import STEP, build
from ml import drivers
from ml.llm import DATA, LANGS, Gemini, digest, grounded, narrative_many, read_json, save_json

PATH = DATA / "insights.json"
SECTIONS = ("price_index", "store_risk", "kinds", "trend", "commissions")


def aggregates(d):
    offers, stores = d["offers"], {s["id"]: s for s in d["stores"]}
    markets, levels, store_counts, changes = defaultdict(list), defaultdict(list), Counter(), defaultdict(list)
    start = drivers.parse(d["now"]) - timedelta(days=d["history_days"])
    for key, o in offers.items():
        markets[o["product_id"]].append(o["prices"][-1])
    refs = {pid: median(values) for pid, values in markets.items()}
    for o in offers.values():
        pid, sid, prices = o["product_id"], o["store_id"], o["prices"]
        category = d["product_meta"][pid]["category"]
        store_counts[sid] += 1
        levels[category, stores[sid]["type"]].append(100 * prices[-1] / refs[pid])
        for i, price in enumerate(prices):
            if (i * STEP).total_seconds() % 86400 == 0:
                changes[(start + i * STEP).date().isoformat(), category].append(100 * (price / prices[0] - 1))
    store_events, kinds = Counter(), Counter()
    for v in d["violations"]:
        kinds[v["kind"]] += 1
        store_events.update(set(v["evidence"].get("stores", [])) if v["kind"] == "SYNC_INCREASE" else [v["store_id"]])
    risk = [{"store_id": sid, "name": s["name"], "offers": store_counts[sid], "signals": store_events[sid],
             "share_pct": round(100 * store_events[sid] / store_counts[sid], 2) if store_counts[sid] else None}
            for sid, s in stores.items()]
    risk.sort(key=lambda r: (-(r["signals"]/r["offers"]) if r["offers"] else 1, r["name"]))
    previous, rank = None, 0
    for index, r in enumerate(risk, 1):
        score = r["signals"]/r["offers"] if r["offers"] else None
        if index == 1 or score != previous:
            rank = index
        previous, r["rank"] = score, rank
    trend = defaultdict(dict)
    for (date, category), values in sorted(changes.items()):
        trend[date][category] = round(mean(values), 3)
    return {"source": "demo", "note": "DEMO MA'LUMOT — sintetik", "as_of": d["now"], "history_days": d["history_days"],
            "price_index": [{"category": c, "type": typ, "index": round(mean(nums), 2), "offers": len(nums)}
                            for (c, typ), nums in sorted(levels.items())],
            "store_risk": risk, "kinds": [{"code": kind, "count": n} for kind, n in kinds.most_common()],
            "trend": [{"date": day, **values} for day, values in trend.items()],
            "commissions": [{"store_id": sid, "name": stores[sid]["name"], "history": sorted(h, key=lambda r: r["at"])}
                            for sid, h in sorted(d["commission_history"].items())]}


def section_text(data, section, lang):
    n = LANGS.index(lang)
    empty = ("Ma‘lumot yetarli emas.", "Недостаточно данных.", "Insufficient data.")[n]
    if section == "price_index":
        vals = [r["index"] for r in data[section]]
        if not vals:
            return empty
        return (f"Do‘kon turlari bo‘yicha indeks {min(vals)} dan {max(vals)} gacha.",
                f"Индексы по типам магазинов лежат в диапазоне от {min(vals)} до {max(vals)}.",
                f"Indices across store types range from {min(vals)} to {max(vals)}.")[n]
    if section == "store_risk":
        if not data[section]:
            return empty
        r = data[section][0]
        return (f"{r['name']} takliflariga nisbatan signal ulushi {r['share_pct']}%.",
                f"У {r['name']} отношение сигналов к предложениям составляет {r['share_pct']}%.",
                f"At {r['name']}, signals amount to {r['share_pct']}% of its offer count.")[n]
    if section == "kinds":
        if not data[section]:
            return empty
        count = data[section][0]["count"]
        return (f"Eng ko‘p uchragan signal turi {count} marta qayd etildi.",
                f"Самый частый тип сигнала отмечен {count} раз.", f"The most frequent signal type appeared {count} times.")[n]
    if section == "trend":
        vals = [v for k, v in (data[section][-1].items() if data[section] else ()) if k != "date"]
        if not vals:
            return empty
        return (f"Davr oxirida kategoriyalardagi o‘zgarish {min(vals)}% dan {max(vals)}% gacha.",
                f"К концу периода изменения по категориям составили от {min(vals)}% до {max(vals)}%.",
                f"At the end of the period, category changes ranged from {min(vals)}% to {max(vals)}%.")[n]
    vals = [r["history"][-1]["rate"] for r in data[section] if r["history"]]
    if not vals:
        return empty
    return (f"Oxirgi komissiya stavkalari {min(vals)}% dan {max(vals)}% gacha.",
            f"Последние ставки комиссий составляют от {min(vals)}% до {max(vals)}%.",
            f"The latest commission rates range from {min(vals)}% to {max(vals)}%.")[n]


def generate(d, client=None, path=PATH, retry_templates=False, progress=False):
    old = read_json(path)
    data = aggregates(d)
    key = digest([3, data])
    notes, rows, jobs = {}, {}, []

    def prepare(target, previous, facts, task):
        for lang in LANGS:
            text = previous.get("text", {}).get(lang)
            source = previous.get("sources", {}).get(lang)
            valid = ((source == "gemini" and grounded(text, facts)) or
                     (source == "template" and text == target["text"][lang]))
            if valid and not (retry_templates and source == "template"):
                target["text"][lang], target["sources"][lang] = text, source
            else:
                jobs.append((target, lang, {"lang": lang, "facts": facts, "task": task,
                                           "fallback": target["text"][lang]}))

    for section in SECTIONS:
        notes[section] = {"text": {lang: section_text(data, section, lang) for lang in LANGS},
                          "sources": dict.fromkeys(LANGS, "template")}
        previous = old.get("narratives", {}).get(section, {}) if old.get("hash") == key else {}
        context = {
            "price_index": "Compare price indices across product categories and store types, relative to market medians.",
            "store_risk": "Compare the share of review signals in each store's offers. These are not proven violations.",
            "kinds": "Describe the most common review signal in plain language. Translate its meaning; never print its code.",
            "trend": "Describe category price changes at the final date, compared to the starting date. Values are percentages.",
            "commissions": "Describe marketplace commission rates and their change, not exchange rates. Rates are percentages.",
        }[section]
        prepare(notes[section], previous, data[section],
                "Write one brief observation about this chart using only its supplied fields. " + context)
    for oid, row in drivers.calculate(d).items():
        fingerprint = digest([2, row])
        previous = old.get("drivers", {}).get(oid, {})
        if previous.get("hash") != fingerprint:
            previous = {}
        rows[oid] = {**drivers.describe(row), "hash": fingerprint}
        prepare(rows[oid], previous, drivers.prompt_facts(row),
                "Write two short sentences on possible factors and the unexplained share. "
                "Explicitly say causation is unproven.")
    counts = Counter(f["code"] for row in rows.values() for f in row["factors"])
    samples = sorted(rows.values(), key=lambda r: (-r["change_pct"], r["offer_id"]))
    examples = [{k: r[k] for k in ("offer_id", "change_pct", "unexplained_pct")} for r in samples[:3]]
    names = {p[0]: p for p in d["products"]}
    from demodata import i18n
    for row in examples:
        pid, sid = row["offer_id"].split("|")
        meta = d["product_meta"][pid]
        row["product"] = dict(i18n.base_i18n(meta["base"]))
        row["pack"] = i18n.pack_i18n(names[pid][2])
        row["store"] = next(s["name"] for s in d["stores"] if s["id"] == sid)
    summary = {"observed": len(rows), "without_rise": len(d["offers"]) - len(rows), "counts": dict(counts), "examples": examples}
    result = {**data, "hash": key, "narratives": notes, "drivers": rows, "drivers_summary": summary}
    if old.get("matching"):
        result["matching"] = old["matching"]
    if result != old:
        save_json(path, result)
    if jobs and client and client.model():
        totals = Counter()
        for offset in range(0, len(jobs), 48):
            batch = jobs[offset:offset + 48]
            outcomes = narrative_many(client, [request for _, _, request in batch])
            for (target, lang, _), (text, source, status) in zip(batch, outcomes):
                target["text"][lang], target["sources"][lang] = text, source
                totals[status] += 1
            save_json(path, result)
            if progress:
                print(f"{min(offset + len(batch), len(jobs))}/{len(jobs)}", dict(totals), flush=True)
    return result


@lru_cache(maxsize=1)
def _saved(path, stamp):
    return read_json(path)


def snapshot():
    try:
        stat = PATH.stat()
        data = _saved(PATH, (stat.st_ino, stat.st_mtime_ns))
        if data.get("drivers_summary") and data.get("narratives"):
            return data
    except OSError:
        pass
    return _offline()


@lru_cache(maxsize=1)
def _offline():
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as folder:
        return generate(build(), path=Path(folder) / "insights.json")


def public_insights():
    return {k: v for k, v in snapshot().items() if k not in ("drivers", "hash")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--retry-templates", action="store_true")
    args = parser.parse_args()
    api = Gemini(max_wait=65)
    try:
        result = generate(build(), api, retry_templates=args.retry_templates, progress=True)
        print("chart_notes", sum(len(x["text"]) for x in result["narratives"].values()),
              "source", dict(Counter(s for x in result["narratives"].values() for s in x["sources"].values())),
              "offers_with_rises", len(result["drivers"]), "without_rise", result["drivers_summary"]["without_rise"])
    finally:
        api.close()
