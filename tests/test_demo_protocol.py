"""Тесты PDF-протокола для нарушений демо-платформы (/demo/violations/{vid}/protocol.pdf)."""
from __future__ import annotations

import base64
import html as html_lib

import pytest
from fastapi.testclient import TestClient

from backend.app import demo_protocol as dp
from backend.app.demo import D, _store_name
from backend.app.inspector_auth import MIN_PBKDF2_ITERATIONS, hash_password
from backend.app.main import app

_AUTH_HEADER = {"Authorization": "Basic " + base64.b64encode(b"inspector:test-pass").decode("ascii")}


@pytest.fixture(autouse=True)
def _inspector_auth(monkeypatch):
    monkeypatch.setenv("INSPECTOR_AUTH_USER", "inspector")
    monkeypatch.setenv(
        "INSPECTOR_AUTH_PASSWORD_HASH",
        hash_password("test-pass", iterations=MIN_PBKDF2_ITERATIONS, salt="testprotosalt1"),
    )
    monkeypatch.delenv("INSPECTOR_AUTH_PASSWORD", raising=False)

DISCLAIMER = (
    "Namoyish ma'lumoti: sintetik, to'qima do'konlar. "
    "Bu hujjat yuridik kuchga ega emas. 48 soat qoidasi — taklif, amaldagi norma emas."
)


def _require_weasyprint() -> None:
    """Пропускает PDF-тесты в окружении без WeasyPrint или системной библиотеки pango."""
    try:
        pytest.importorskip("weasyprint")
        import weasyprint
        weasyprint.HTML(string="<p>x</p>").write_pdf()   # pango подгружается лениво, проверяем по-настоящему
    except OSError as exc:
        pytest.skip(f"WeasyPrint/pango mavjud emas: {exc}")


def _first(kind: str) -> dict:
    return next(v for v in D()["violations"] if v["kind"] == kind)


def test_html_renders_for_all_violations():
    violations = D()["violations"]
    assert len(violations) > 100
    for v in violations:
        text = html_lib.unescape(dp.render_demo_html(v["id"]))
        assert v["id"] in text
        assert dp.KIND_UZ[v["kind"]] in text
        assert v["severity"] in text
        assert v["summary_uz"] in text
        assert v["recommendation"]["text"] in text
        assert "2026-12-02 12:00 UTC" in text
        assert "Imzo" in text
        assert DISCLAIMER in text


def test_fake_discount_has_chart_and_clean_uzbek_evidence():
    v = _first("FAKE_DISCOUNT")
    text = html_lib.unescape(dp.render_demo_html(v["id"]))
    for needle in [v["id"], "Soxta chegirma", "FACT", v["store_name"], v["product_name"], "30 kunlik eng past narx",
                   "<svg", "<polyline", DISCLAIMER]:
        assert needle in text, needle
    # Технические поля evidence не должны попадать в таблицу протокола.
    for technical_key in ["pre_discount_min_snapshot_ref", "pre_discount_min_snapshot_id", "price_kind", "sku_id"]:
        assert technical_key not in text


def test_commission_and_cartel_violations_without_single_offer_chart():
    # Нарушение по комиссии: product_id=None — не падает и не рисует график цены товара.
    vc = next(v for v in D()["violations"] if v["product_id"] is None)
    html_comm = html_lib.unescape(dp.render_demo_html(vc["id"]))
    assert "Komissiya xabarnomasiz" in html_comm
    assert vc["store_name"] in html_comm
    assert "8.0%" in html_comm and "11.0%" in html_comm
    assert "<svg" not in html_comm
    assert DISCLAIMER in html_comm

    # Картельный сигнал: store_id=None — список магазинов из evidence, без графика одного магазина.
    vs = _first("SYNC_INCREASE")
    html_sync = html_lib.unescape(dp.render_demo_html(vs["id"]))
    assert "Kartel signali" in html_sync
    for sid in vs["evidence"]["stores"]:
        assert _store_name(sid) in html_sync
    assert "<svg" not in html_sync


def test_demo_chart_edge_cases():
    assert dp.build_demo_chart([]) is None
    one = dp.build_demo_chart([{"ts": "2026-12-02T12:00:00Z", "price": 10000}])
    assert one is not None and one["n"] == 1 and len(one["points"].split()) == 2
    flat = dp.build_demo_chart([
        {"ts": "2026-11-02T12:00:00Z", "price": 10000},
        {"ts": "2026-12-02T12:00:00Z", "price": 10000},
    ], old_price=12000, pre_discount_min=10000, event_ts="2026-12-02T12:00:00Z")
    assert flat is not None and flat["y_old"] is not None and flat["event_dot"] is not None


def test_endpoint_404_and_pdf_headers(monkeypatch):
    client = TestClient(app, headers=_AUTH_HEADER)
    assert client.get("/demo/violations/v_99999/protocol.pdf").status_code == 404
    # Проверяем роутинг и заголовки ответа даже без установленного WeasyPrint.
    monkeypatch.setattr(dp, "render_demo_protocol", lambda vid: b"%PDF-1.4\n%%EOF\n")
    r_ok = client.get("/demo/violations/v_2/protocol.pdf")
    assert r_ok.status_code == 200
    assert r_ok.headers["content-type"] == "application/pdf"
    assert 'filename="demo_protocol_v_2.pdf"' in r_ok.headers["content-disposition"]
    assert r_ok.content.startswith(b"%PDF")


def test_real_pdf_for_each_violation_kind_including_commission():
    _require_weasyprint()
    client = TestClient(app, headers=_AUTH_HEADER)
    kinds = sorted({v["kind"] for v in D()["violations"]})
    assert "NO_NOTICE_COMMISSION" in kinds
    for kind in kinds:
        v = _first(kind)
        pdf = dp.render_demo_protocol(v["id"])
        assert pdf.startswith(b"%PDF"), f"PDF не сгенерирован для {v['id']} ({kind})"
        resp = client.get(f"/demo/violations/{v['id']}/protocol.pdf")
        assert resp.status_code == 200 and resp.headers["content-type"] == "application/pdf"


def test_protocol_low_price_anomaly_uses_minus_sign_and_hides_internal_error(monkeypatch):
    rows = dp._build_evidence_rows({
        "kind": "PRICE_ANOMALY",
        "evidence": {"store": "s01", "price": 4000, "median": 10000, "deviation_pct": 60.0},
    })
    assert ("Medianadan ogʻish", "-60.0%") in rows

    def boom(_vid: str) -> bytes:
        raise OSError("secret /internal/lib/pango.so missing")

    monkeypatch.setattr(dp, "render_demo_protocol", boom)
    resp = TestClient(app, headers=_AUTH_HEADER).get("/demo/violations/v_2/protocol.pdf")
    assert resp.status_code == 500
    assert "/internal/lib" not in resp.text
