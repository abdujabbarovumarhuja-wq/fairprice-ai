"""PDF-протокол для нарушений демо-платформы (/demo/violations/{vid}/protocol.pdf).

Использует только данные из backend.app.demo.D() и вспомогательные функции demo.py.
Jinja2-шаблон demo_protocol.html -> HTML -> WeasyPrint -> PDF.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape

from ml.gen_explanations import entry_for
from backend.app.demo import D, _offer_view, _product, _store_name
from backend.app.inspector_auth import require_inspector_auth
from backend.app.legal import legal_for

log = logging.getLogger("fairprice.protocol")
router = APIRouter(prefix="/demo", tags=["demo"])

TEMPLATES = Path(__file__).parent / "templates"
_env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))

# Размеры SVG-графика (в единицах viewBox).
W, H, PAD_L, PAD_R, PAD_T, PAD_B = 500, 148, 72, 12, 14, 24

# Названия видов нарушений на узбекском языке (латиница).
KIND_UZ: dict[str, str] = {
    "FAKE_DISCOUNT": "Soxta chegirma",
    "NO_NOTICE_INCREASE": "Xabarnomasiz oshirish",
    "NOTICE_TOO_LATE": "Xabar kech",
    "NO_NOTICE_COMMISSION": "Komissiya xabarnomasiz",
    "SYNC_INCREASE": "Kartel signali",
    "PRICE_ANOMALY": "Anomaliya",
    "PRICE_GOUGING": "Yuqori narx",
    "INSTALLMENT_MARKUP": "Muddatli to'lov ustamasi",
    "FAKE_SCARCITY": "Sun'iy tanqislik",
    "PRICE_SPIKE_BEFORE_DISCOUNT": "Aksiyadan oldingi narx sakrashi (PELT)",
    "CROWD_REPORT": "Iste'molchilar shikoyati (3+ signal)",
}


def document_seal(violation: dict[str, Any], demo_now: str) -> dict[str, str]:
    """SHA-256 цифровой штамп протокола и верификационный QR-код (SVG)."""
    canonical = json.dumps(
        {
            "id": violation.get("id"),
            "kind": violation.get("kind"),
            "severity": violation.get("severity"),
            "store_id": violation.get("store_id"),
            "product_id": violation.get("product_id"),
            "evidence": violation.get("evidence") or {},
            "demo_now": demo_now,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    verify_uri = f"fairprice://verify/{violation.get('id')}/{sha[:16]}"
    qr_svg = ""
    try:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(verify_uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=4, border=1)
        buf = io.BytesIO()
        img.save(buf)
        qr_svg = buf.getvalue().decode("utf-8")
    except Exception:  # noqa: BLE001
        qr_svg = ""
    return {"sha256": sha, "short_hash": sha[:16].upper(), "verify_uri": verify_uri, "qr_svg": qr_svg}

REC_ACTION_UZ: dict[str, str] = {
    "approve": "Tasdiqlash tavsiyasi",
    "review": "Inspektor tekshiruvi tavsiyasi",
    "reject": "Buzilish sifatida rasmiylashtirish tavsiyasi",
}


def _fmt_som(value: float | int) -> str:
    """Форматирует цену: 84800 -> '84 800 soʻm'."""
    return f"{int(round(value)):,}".replace(",", " ") + " soʻm"


def _fmt_num(value: float | int) -> str:
    """Форматирует число без единицы: 84800 -> '84 800'."""
    return f"{int(round(value)):,}".replace(",", " ")


def _fmt_pct(value: float | int) -> str:
    """Форматирует процент: 24.5 -> '24.5%'."""
    return f"{float(value):.1f}%"


def _fmt_ts_full(ts: str) -> str:
    """Форматирует ISO-дату в читаемый вид UTC: '2026-12-02T12:00:00Z' -> '2026-12-02 12:00 UTC'."""
    s = str(ts).replace("T", " ")
    return f"{s[:16]} UTC"


def _fmt_ts_short(ts: str) -> str:
    """Короткая подпись даты для оси X графика: '2026-11-02T12:00:00Z' -> '11-02'."""
    return str(ts)[5:10]


def _resolve_store_name(store_id: str | None) -> str:
    """Возвращает название магазина или маркетплейса из демо-данных."""
    if not store_id:
        return "—"
    name = _store_name(store_id)
    if name != store_id:
        return name
    for m in D().get("marketplaces", []):
        if m["id"] == store_id:
            return m["name"]
    return store_id


def _build_evidence_rows(violation: dict[str, Any]) -> list[tuple[str, str]]:
    """Отбирает только понятные инспектору поля evidence и переводит ключи на узбекский."""
    ev = violation.get("evidence") or {}
    kind = violation.get("kind")
    rows: list[tuple[str, str]] = []

    if kind in ("NO_NOTICE_INCREASE", "NOTICE_TOO_LATE"):
        if ev.get("old_price") is not None:
            rows.append(("Oshirishdan oldingi narx", _fmt_som(ev["old_price"])))
        if ev.get("new_price") is not None:
            rows.append(("Yangi narx", _fmt_som(ev["new_price"])))
        if ev.get("increase_pct") is not None:
            rows.append(("Oshish foizi", f"+{_fmt_pct(ev['increase_pct'])}"))
        if ev.get("old") is not None:
            rows.append(("Oldingi komissiya", _fmt_pct(ev["old"])))
        if ev.get("new") is not None:
            rows.append(("Yangi komissiya", _fmt_pct(ev["new"])))
        if ev.get("observed_at"):
            rows.append(("Qayd etilgan vaqt", _fmt_ts_full(ev["observed_at"])))
        elif ev.get("at"):
            rows.append(("Oʻzgarish vaqti", _fmt_ts_full(ev["at"])))
        if ev.get("lead_hours") is not None:
            rows.append(("Xabar berish muddati", f"{float(ev['lead_hours']):.1f} soat"))
    elif kind == "FAKE_DISCOUNT":
        if ev.get("claimed_old_price") is not None:
            rows.append(("Eʼlon qilingan «eski» narx", _fmt_som(ev["claimed_old_price"])))
        if ev.get("pre_discount_min") is not None:
            rows.append(("30 kunlik eng past narx", _fmt_som(ev["pre_discount_min"])))
        if ev.get("pre_discount_min_at"):
            rows.append(("Eng past narx sanasi", _fmt_ts_full(ev["pre_discount_min_at"])))
        if ev.get("discount_started_at"):
            rows.append(("Chegirma boshlangan vaqt", _fmt_ts_full(ev["discount_started_at"])))
        if ev.get("window_days") is not None:
            rows.append(("Tekshirilgan davr", f"{ev['window_days']} kun"))
        if ev.get("comparable_snapshots") is not None:
            rows.append(("Solishtirilgan kuzatuvlar", f"{ev['comparable_snapshots']} ta"))
    elif kind == "SYNC_INCREASE":
        if ev.get("stores"):
            names = ", ".join(_resolve_store_name(s) for s in ev["stores"])
            rows.append(("Ishtirokchi doʻkonlar", names))
        if ev.get("from"):
            rows.append(("Oraliq boshi", _fmt_ts_full(ev["from"])))
        if ev.get("to"):
            rows.append(("Oraliq oxiri", _fmt_ts_full(ev["to"])))
    elif kind == "INSTALLMENT_MARKUP":
        if ev.get("price") is not None:
            rows.append(("Naqd narx", _fmt_som(ev["price"])))
        if ev.get("monthly") is not None and ev.get("months") is not None:
            rows.append(("Oylik to'lov", f"{_fmt_som(ev['monthly'])} × {ev['months']} oy"))
        if ev.get("total") is not None:
            rows.append(("Jami to'lov", _fmt_som(ev["total"])))
        if ev.get("overpay") is not None:
            rows.append(("Ortiqcha to'lov", _fmt_som(ev["overpay"])))
        if ev.get("overpay_pct") is not None:
            rows.append(("Ustama", f"+{_fmt_pct(ev['overpay_pct'])}"))
    elif kind == "FAKE_SCARCITY":
        if ev.get("stock") is not None:
            rows.append(("«Dona qoldi» yozuvi", str(ev["stock"])))
        if ev.get("carts") is not None:
            rows.append(("«Savatda» yozuvi", str(ev["carts"])))
        if ev.get("hours") is not None:
            rows.append(("O'zgarmagan vaqt", f"{ev['hours']} soat"))
        if ev.get("points") is not None:
            rows.append(("Kuzatuvlar soni", f"{ev['points']} ta"))
    elif kind in ("PRICE_ANOMALY", "PRICE_GOUGING"):
        if ev.get("store"):
            rows.append(("Doʻkon", _resolve_store_name(ev["store"])))
        if ev.get("price") is not None:
            rows.append(("Doʻkondagi narx", _fmt_som(ev["price"])))
        if ev.get("median") is not None:
            rows.append(("Bozor medianasi", _fmt_som(ev["median"])))
        if ev.get("deviation_pct") is not None:
            sign = "-" if (ev.get("price") is not None and ev.get("median") is not None and ev["price"] < ev["median"]) else "+"
            rows.append(("Medianadan ogʻish", f"{sign}{_fmt_pct(ev['deviation_pct'])}"))
    elif kind == "NO_NOTICE_COMMISSION":
        if ev.get("old") is not None:
            rows.append(("Oldingi komissiya", _fmt_pct(ev["old"])))
        if ev.get("new") is not None:
            rows.append(("Yangi komissiya", _fmt_pct(ev["new"])))
        if ev.get("at"):
            rows.append(("Oʻzgarish vaqti", _fmt_ts_full(ev["at"])))
    elif kind == "PRICE_SPIKE_BEFORE_DISCOUNT":
        if ev.get("baseline_price") is not None:
            rows.append(("Asosiy narx (PELT)", _fmt_som(ev["baseline_price"])))
        if ev.get("peak_price") is not None:
            rows.append(("Chegirmadan oldingi choʻqqi", _fmt_som(ev["peak_price"])))
        if ev.get("after_price") is not None:
            rows.append(("Chegirma davridagi narx", _fmt_som(ev["after_price"])))
        if ev.get("increase_pct") is not None:
            rows.append(("Sakrash foizi", f"+{_fmt_pct(ev['increase_pct'])}"))
    elif kind == "CROWD_REPORT":
        if ev.get("reports_count") is not None:
            rows.append(("Xaridorlar murojaati soni", f"{ev['reports_count']} ta"))
        if ev.get("latest_note"):
            rows.append(("Oxirgi izoh", str(ev["latest_note"])))
    else:
        # Запасной вывод для незнакомого типа нарушения без служебных полей.
        for k, v in ev.items():
            if v is not None and not isinstance(v, dict):
                rows.append((str(k), str(v)))

    return rows


def build_demo_chart(
    history: list[dict[str, Any]],
    old_price: int | None = None,
    pre_discount_min: int | None = None,
    event_ts: str | None = None,
) -> dict[str, Any] | None:
    """Строит координаты SVG-графика цены за 30 дней. Безопасен при 0/1 точке и ровной цене."""
    pts = [h for h in history if h.get("price") is not None]
    if not pts:
        return None

    prices = [int(h["price"]) for h in pts]
    refs = list(prices)
    if old_price is not None:
        refs.append(int(old_price))
    if pre_discount_min is not None:
        refs.append(int(pre_discount_min))

    hi_raw, lo_raw = max(refs), min(refs)
    margin = max((hi_raw - lo_raw) * 0.12, hi_raw * 0.03, 1.0)
    hi = hi_raw + margin
    lo = max(0.0, lo_raw - margin)
    span = (hi - lo) or 1.0

    def y(v: float) -> float:
        return round(PAD_T + (H - PAD_T - PAD_B) * (hi - v) / span, 1)

    n = len(prices)
    if n == 1:
        xs = [float(PAD_L), float(W - PAD_R)]
        plot_prices = prices * 2
    else:
        xs = [PAD_L + (W - PAD_L - PAD_R) * (i / (n - 1)) for i in range(n)]
        plot_prices = prices

    coords = [(round(x, 1), y(p)) for x, p in zip(xs, plot_prices)]
    points_str = " ".join(f"{x},{yv}" for x, yv in coords)
    baseline_y = H - PAD_B
    area_points = f"{coords[0][0]},{baseline_y} {points_str} {coords[-1][0]},{baseline_y}"

    # Сетка: верхняя, средняя и нижняя горизонтальные линии.
    mid_val = (hi_raw + lo_raw) / 2
    grid = [
        {"y": y(hi_raw), "label": _fmt_num(hi_raw)},
        {"y": y(mid_val), "label": _fmt_num(mid_val)},
        {"y": y(lo_raw), "label": _fmt_num(lo_raw)},
    ]

    # Отмечаем точку события (например, момент повышения цены), если дата есть в истории.
    event_dot = None
    if event_ts and n > 1:
        target = str(event_ts)[:16]
        for idx, h in enumerate(pts):
            if str(h["ts"])[:16] == target:
                event_dot = {"x": round(xs[idx], 1), "y": y(prices[idx])}
                break

    return {
        "w": W,
        "h": H,
        "pad_l": PAD_L,
        "pad_r": PAD_R,
        "pad_b": PAD_B,
        "points": points_str,
        "area_points": area_points,
        "grid": grid,
        "x_last": coords[-1][0],
        "y_last": coords[-1][1],
        "x_mid": round((PAD_L + W - PAD_R) / 2, 1),
        "y_old": y(old_price) if old_price is not None else None,
        "old_label": _fmt_num(old_price) if old_price is not None else None,
        "y_min_ref": y(pre_discount_min) if pre_discount_min is not None else None,
        "event_dot": event_dot,
        "t_first": _fmt_ts_short(pts[0]["ts"]),
        "t_mid": _fmt_ts_short(pts[len(pts) // 2]["ts"]),
        "t_last": _fmt_ts_short(pts[-1]["ts"]),
        "min": min(prices),
        "max": max(prices),
        "last": prices[-1],
        "n": len(pts),
    }


def _find_violation(vid: str) -> dict[str, Any]:
    """Ищет нарушение по идентификатору в демо-наборе или возвращает 404."""
    for v in D()["violations"]:
        if v["id"] == vid:
            return v
    raise HTTPException(404, "Buzilish topilmadi")


def render_demo_html(vid: str) -> str:
    """Рендерит HTML-версию протокола для демо-нарушения `vid`."""
    d = D()
    v = _find_violation(vid)
    pid = v.get("product_id")
    sid = v.get("store_id")
    ev = v.get("evidence") or {}

    product = _product(pid) if pid else None

    # Имя магазина/маркетплейса; для картельного сигнала — список участвующих магазинов.
    if sid:
        store_display = _resolve_store_name(sid)
    elif ev.get("stores"):
        store_display = ", ".join(_resolve_store_name(s) for s in ev["stores"])
    else:
        store_display = "—"

    # График строим только когда нарушение относится к конкретной паре (магазин, товар).
    offer = None
    chart = None
    chart_note = "Ushbu buzilish uchun yakka doʻkon va tovar kesimidagi 30 kunlik narx grafigi qoʻllanilmaydi."
    if pid and sid and f"{pid}|{sid}" in d["offers"]:
        offer = _offer_view(pid, sid, history=True)
        chart = build_demo_chart(
            offer.get("history") or [],
            old_price=offer.get("old_price"),
            pre_discount_min=ev.get("pre_discount_min"),
            event_ts=ev.get("observed_at"),
        )
    elif not pid:
        chart_note = "Bu buzilish marketplace komissiyasiga tegishli — tovar narxi grafigi mavjud emas."
    elif not sid:
        chart_note = "Bu signal bir necha doʻkon boʻyicha qayd etilgan — yakka doʻkon narx grafigi koʻrsatilmaydi."

    rec = v.get("recommendation") or {}
    explanation = entry_for(v, "uz")
    legal = legal_for(v["kind"])
    seal = document_seal(v, d["now"])
    return _env.get_template("demo_protocol.html").render(
        violation=v,
        legal=legal,
        legal_proposal_only=all(item["status"] == "proposal" for item in legal),
        ai_text=explanation["text"] if explanation and explanation["source"] == "gemini" else None,
        demo_now=_fmt_ts_full(d["now"]),
        kind_uz=KIND_UZ.get(v["kind"], v["kind"]),
        store_display=store_display,
        product=product,
        offer=offer,
        evidence_rows=_build_evidence_rows(v),
        recommendation_text=rec.get("text") or "Qoʻshimcha tekshiruv tavsiya etiladi.",
        rec_action_uz=REC_ACTION_UZ.get(rec.get("action", ""), "Tizim tavsiyasi"),
        chart=chart,
        chart_note=chart_note,
        seal=seal,
    )


def render_demo_protocol(vid: str) -> bytes:
    """Генерирует PDF-байты протокола для демо-нарушения `vid` через WeasyPrint."""
    from weasyprint import HTML  # тяжёлый импорт; нужен pango в системе (см. Dockerfile)

    return HTML(string=render_demo_html(vid), base_url=str(TEMPLATES)).write_pdf()


@router.get("/violations/{vid}/protocol.pdf", dependencies=[Depends(require_inspector_auth)])
def demo_violation_protocol(vid: str) -> Response:
    """Возвращает PDF-протокол для нарушения демо-платформы."""
    # Проверяем наличие нарушения до вызова WeasyPrint, чтобы для несуществующего vid всегда был 404.
    _find_violation(vid)
    try:
        pdf = render_demo_protocol(vid)
    except (ImportError, OSError):  # нет weasyprint/pango в системе — см. Dockerfile
        log.exception("PDF render failed for violation %s", vid)
        raise HTTPException(500, "PDF yaratishda server xatosi yuz berdi.") from None
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="demo_protocol_{vid}.pdf"',
            "Cache-Control": "private, no-store",
        },
    )
