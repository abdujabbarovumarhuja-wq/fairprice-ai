"""Standard Price Feed Adapters (YML/XML, JSON, CSV) for FairPrice AI.

Supports retail feeds from 1C, Billz, Regos, MoySklad, and Yandex Market YML format.
XML parsing explicitly rejects DOCTYPE/ENTITY declarations to prevent XXE/billion-laughs attacks.
"""
from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from typing import Any

MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_FEED_ITEMS = 1000
_XML_UNSAFE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.I)


def _pos_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    if isinstance(val, (int, float)):
        n = int(round(val))
        return n if n > 0 else None
    cleaned = re.sub(r"[^\d.]", "", str(val).replace(",", "."))
    if not cleaned:
        return None
    try:
        n = int(round(float(cleaned)))
        return n if n > 0 else None
    except ValueError:
        return None


def _nonneg_int(val: Any) -> int:
    if val is None or isinstance(val, bool) or val == "":
        return 0
    try:
        n = int(float(str(val).strip()))
        return max(0, n)
    except ValueError:
        return 0


def _norm_row(name: Any, price: Any, old_price: Any = None, qty: Any = 0, category: Any = "", sku: Any = "") -> dict[str, Any] | None:
    title = str(name or "").strip()[:140]
    p = _pos_int(price)
    if not title or p is None:
        return None
    op = _pos_int(old_price)
    return {
        "sku": str(sku or "").strip()[:64] or None,
        "name": title,
        "price": p,
        "old_price": op if (op and op > p) else None,
        "qty": _nonneg_int(qty),
        "category": str(category or "").strip()[:64] or None,
    }


def parse_json_feed(raw: bytes) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8-sig"))
    items = data if isinstance(data, list) else (data.get("items") or data.get("offers") or data.get("products") or [])
    if not isinstance(items, list):
        raise ValueError("JSON feed must contain a list of items/offers")
    out: list[dict[str, Any]] = []
    for row in items[:MAX_FEED_ITEMS]:
        if not isinstance(row, dict):
            continue
        norm = _norm_row(
            row.get("name") or row.get("title") or row.get("nom"),
            row.get("price") or row.get("narx"),
            row.get("old_price") or row.get("oldPrice") or row.get("old"),
            row.get("qty") if row.get("qty") is not None else row.get("stock", row.get("soni", 0)),
            row.get("category") or row.get("tur") or "",
            row.get("sku") or row.get("id") or "",
        )
        if norm:
            out.append(norm)
    return out


def parse_csv_feed(raw: bytes) -> list[dict[str, Any]]:
    text = raw.decode("utf-8-sig")
    head = text.splitlines()[0] if text.strip() else ""
    delim = max(",;\t", key=head.count) if head else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    out: list[dict[str, Any]] = []
    for i, row in enumerate(reader):
        if i >= MAX_FEED_ITEMS:
            break
        lower = {(k or "").strip().lower(): v for k, v in row.items()}
        norm = _norm_row(
            lower.get("name") or lower.get("nom") or lower.get("title") or lower.get("товар"),
            lower.get("price") or lower.get("narx") or lower.get("цена"),
            lower.get("old_price") or lower.get("eski_narx") or lower.get("старая_цена"),
            lower.get("qty") or lower.get("soni") or lower.get("stock") or 0,
            lower.get("category") or lower.get("tur") or lower.get("категория") or "",
            lower.get("sku") or lower.get("id") or "",
        )
        if norm:
            out.append(norm)
    return out


def parse_yml_feed(raw: bytes) -> list[dict[str, Any]]:
    if _XML_UNSAFE.search(raw):
        raise ValueError("XML DOCTYPE/ENTITY declarations are forbidden")
    root = ET.fromstring(raw.decode("utf-8-sig"))
    categories: dict[str, str] = {}
    for cat in root.iter("category"):
        cid = cat.attrib.get("id")
        if cid and cat.text:
            categories[cid] = cat.text.strip()
    out: list[dict[str, Any]] = []
    for offer in root.iter("offer"):
        if len(out) >= MAX_FEED_ITEMS:
            break
        def _text(tag: str) -> str | None:
            el = offer.find(tag)
            return el.text.strip() if el is not None and el.text else None

        cat_id = _text("categoryId")
        norm = _norm_row(
            _text("name") or _text("model"),
            _text("price"),
            _text("oldprice") or _text("old_price"),
            _text("count") or _text("quantity") or _text("stock") or 0,
            categories.get(cat_id or "", cat_id or ""),
            offer.attrib.get("id") or _text("vendorCode") or "",
        )
        if norm:
            out.append(norm)
    return out


def parse_feed(fmt: str, raw: bytes) -> list[dict[str, Any]]:
    if len(raw) > MAX_FEED_BYTES:
        raise ValueError("Feed exceeds 2 MB limit")
    kind = fmt.strip().lower().lstrip(".")
    if kind == "json":
        return parse_json_feed(raw)
    if kind == "csv":
        return parse_csv_feed(raw)
    if kind in ("yml", "xml"):
        return parse_yml_feed(raw)
    raise ValueError(f"Unsupported feed format: {fmt}")
