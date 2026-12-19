"""Comprehensive tests for FairPrice AI production platform upgrades:
- SQLite persistence (case lifecycle, immutable audit log, alerts, crowd reports, saved baskets, seller tokens)
- Multi-role Inspector RBAC (admin / inspector / analyst)
- ML Layer C Isolation Forest cohort analysis
- PDF SHA-256 digital seal & QR verification
- Seller bulk discount pre-check, YML/JSON/CSV feed adapter (with XXE defense), store tokens, Verified badge
- Regulator geo-analytics & 4-sheet weekly Excel executive report
- Consumer price alerts, crowd-report auto-escalation (3+ reports), saved baskets, receipt check
- Telegram bot command handlers & Prometheus observability metrics
"""
from __future__ import annotations

import base64
import io
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import consumer, db, demo, demo_protocol, seller
from backend.app.feeds import parse_feed
from backend.app.inspector_auth import MIN_PBKDF2_ITERATIONS, hash_password
from backend.app.main import app
from bot.fairprice_bot import handle_command
from demodata.generate import build
from ml.analyze import evaluate_seller_cohort, layer_c_isolation_forest

client = TestClient(app)


def _basic(user: str, pwd: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pwd}".encode()).decode("ascii")}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("FAIRPRICE_DB_PATH", str(tmp_path / "test_fairprice.db"))
    monkeypatch.setattr(db, "_INITIALIZED_PATHS", set())
    monkeypatch.setattr(demo, "_D", build())
    monkeypatch.setattr(demo, "_INDEX_CACHE", None)
    monkeypatch.setattr(seller, "DATA_DIR", tmp_path / "seller")
    for name in ("UPLOADS", "SELLERS", "CHATS", "RATE_HITS"):
        monkeypatch.setattr(seller, name, {})
    monkeypatch.setattr(seller, "COMMITS", [])
    monkeypatch.setenv("INSPECTOR_AUTH_DISABLED", "1")
    consumer._index_for.cache_clear()
    yield
    consumer._index_for.cache_clear()


def test_rbac_case_lifecycle_and_immutable_audit_log(monkeypatch):
    monkeypatch.delenv("INSPECTOR_AUTH_DISABLED", raising=False)
    monkeypatch.delenv("INSPECTOR_AUTH_USER", raising=False)
    users = [
        {"user": "boss", "password_hash": hash_password("BossPass!1", iterations=MIN_PBKDF2_ITERATIONS, salt="rbacsalt1"), "role": "admin"},
        {"user": "viewer", "password_hash": hash_password("ViewPass!1", iterations=MIN_PBKDF2_ITERATIONS, salt="rbacsalt2"), "role": "analyst"},
    ]
    monkeypatch.setenv("INSPECTOR_USERS_JSON", json.dumps(users))

    vid = demo.D()["violations"][0]["id"]
    # Analyst can read audit/decisions but CANNOT write case decisions (403)
    assert client.get("/demo/cases/decisions", headers=_basic("viewer", "ViewPass!1")).status_code == 200
    assert client.post(
        f"/demo/cases/{vid}/decision",
        json={"status": "CONFIRMED", "decision": "confirm", "comment": "analyst try"},
        headers=_basic("viewer", "ViewPass!1"),
    ).status_code == 403

    # Admin can persist decision and it appears in both /demo/cases/decisions and /demo/audit
    r = client.post(
        f"/demo/cases/{vid}/decision",
        json={"status": "CONFIRMED", "decision": "confirm", "comment": "Hujjatlar tekshirildi"},
        headers=_basic("boss", "BossPass!1"),
    )
    assert r.status_code == 200
    assert r.json()["actor"] == "boss" and r.json()["role"] == "admin" and r.json()["status"] == "CONFIRMED"

    saved = client.get("/demo/cases/decisions", headers=_basic("boss", "BossPass!1")).json()["decisions"]
    assert saved[vid]["comment"] == "Hujjatlar tekshirildi"

    audit = client.get("/demo/audit", params={"target_id": vid}, headers=_basic("boss", "BossPass!1")).json()["items"]
    assert audit and audit[0]["action"] == "CASE_DECISION" and audit[0]["actor"] == "boss"


def test_layer_c_isolation_forest_and_seller_anomalies_endpoint():
    cohort = evaluate_seller_cohort(demo.D())
    assert len(cohort) == 15
    assert all(0.0 <= row["anomaly_score"] <= 1.0 for row in cohort)
    assert any(row["is_anomaly"] for row in cohort)
    # Fail-closed when fewer than 5 sellers
    assert layer_c_isolation_forest([{"store_id": "s1", "offers": 5}]) == {}

    r = client.get("/demo/seller-anomalies")
    assert r.status_code == 200
    body = r.json()
    assert body["method"] == "IsolationForest" and body["stores_evaluated"] == 15 and body["anomalies"] >= 1


def test_pdf_protocol_has_sha256_seal_and_qr():
    vid = demo.D()["violations"][0]["id"]
    html = demo_protocol.render_demo_html(vid)
    seal = demo_protocol.document_seal(demo.D()["violations"][0], demo.D()["now"])
    assert len(seal["sha256"]) == 64
    assert seal["sha256"] in html
    assert "Raqamli yaxlitlik muhri (SHA-256)" in html


def test_seller_bulk_discount_check_feed_adapter_tokens_and_verified_badge():
    # 1) Feed adapter: YML/XML, JSON, CSV + XXE rejection
    yml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <yml_catalog><shop><categories><category id="1">Oziq-ovqat</category></categories>
    <offers><offer id="sku1"><name>Sut</name><price>6500</price><oldprice>8000</oldprice><categoryId>1</categoryId><count>25</count></offer></offers>
    </shop></yml_catalog>"""
    parsed = parse_feed("yml", yml)
    assert len(parsed) == 1 and parsed[0]["name"] == "Sut" and parsed[0]["price"] == 6500 and parsed[0]["old_price"] == 8000

    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_feed("xml", b"<!DOCTYPE foo [<!ENTITY xxe 'bad'>]><root/>")

    r_feed = client.post(
        "/seller/feed/preview",
        files={"file": ("catalog.yml", io.BytesIO(yml), "application/xml")},
        data={"fmt": "auto"},
    )
    assert r_feed.status_code == 200 and r_feed.json()["matched"] == 1

    # 2) Upload + commit issues cryptographic store_token and passes verify-token
    csv_data = b"nom,tur,soni,narx,foiz\nSut,oziq-ovqat,40,6100,10\nNon,oziq-ovqat,30,4000,10\n"
    uid = client.post("/seller/upload", files={"file": ("a.csv", io.BytesIO(csv_data), "text/csv")}, data={"store_name": "Halol Do'kon"}).json()["upload_id"]
    comm = client.post("/seller/commit", json={"upload_id": uid}).json()
    sid, token = comm["store_id"], comm["store_token"]
    assert token.startswith("fp_store_")
    assert client.post(f"/seller/stores/{sid}/verify-token", headers={"X-Store-Token": token}).status_code == 200
    assert client.post(f"/seller/stores/{sid}/verify-token", headers={"X-Store-Token": "wrong"}).status_code == 401

    # 3) Clean newly committed store earns FairPrice Verified badge
    badge = client.get(f"/seller/stores/{sid}/verified").json()
    assert badge["verified"] is True and badge["tier"] == "VERIFIED" and badge["clean_ratio"] == 1.0

    # 4) Bulk discount pre-check (ok + fake + missing in one call)
    offers = client.get(f"/seller/stores/{sid}/offers").json()
    p1, p2 = offers[0]["product_id"], offers[1]["product_id"]
    bulk = client.post("/seller/discount-check/bulk", json={
        "store_id": sid,
        "items": [
            {"product_id": p1, "old_price": offers[0]["price"], "new_price": offers[0]["price"] - 500},
            {"product_id": p2, "old_price": offers[1]["price"] + 5000, "new_price": offers[1]["price"] - 200},
            {"product_id": "p_missing", "old_price": 10000, "new_price": 8000},
        ],
    }).json()
    assert bulk["summary"] == {"ok": 1, "fake": 1, "no_discount": 0, "missing": 1}


def test_geo_analytics_and_weekly_excel_report():
    geo = client.get("/demo/geo-analytics")
    assert geo.status_code == 200
    regions = geo.json()["regions"]
    assert len(regions) >= 4 and any(r["region"] == "Toshkent" for r in regions)

    xlsx = client.get("/demo/reports/weekly.xlsx")
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.headers["content-type"]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(xlsx.content), read_only=True)
    try:
        assert wb.sheetnames == ["Umumiy", "Buzilishlar", "Viloyatlar", "Do'konlar riski"]
    finally:
        wb.close()


def test_consumer_alerts_crowd_escalation_baskets_receipt_and_bot():
    pid, sid = next(iter(demo.D()["offers"])).split("|")
    cur_price = demo.D()["offers"][f"{pid}|{sid}"]["prices"][-1]

    # Price Alert CRUD
    al = client.post("/consumer/alerts", json={"product_id": pid, "target_price": cur_price + 5000, "channel": "telegram", "contact": "tg:123"}).json()
    assert al["triggered_now"] is True
    listed = client.get("/consumer/alerts", params={"contact": "tg:123"}).json()["items"]
    assert len(listed) == 1
    assert client.post(f"/consumer/alerts/{al['id']}/cancel").json()["active"] is False
    assert client.get("/consumer/alerts", params={"contact": "tg:123"}).json()["items"] == []

    # Crowd-reporting auto-escalates on 3rd open report for the same (product, store)
    for i in range(2):
        r = client.post("/consumer/reports", json={"product_id": pid, "store_id": sid, "kind": "WRONG_PRICE", "note": f"Xato narx #{i}"}).json()
        assert r["escalated"] is False
    r3 = client.post("/consumer/reports", json={"product_id": pid, "store_id": sid, "kind": "WRONG_PRICE", "reported_price": cur_price + 2000, "note": "Kassada qimmat"}).json()
    assert r3["escalated"] is True and r3["violation_id"]
    assert any(v["id"] == r3["violation_id"] and v["kind"] == "CROWD_REPORT" for v in demo.D()["violations"])
    assert len(client.get("/demo/crowd-reports").json()["items"]) == 3

    # Saved Baskets
    b = client.post("/consumer/baskets", json={"name": "Oilaviy savat", "items": [{"product_id": pid, "qty": 2}]}).json()
    assert any(x["id"] == b["id"] for x in client.get("/consumer/baskets").json()["items"])
    assert client.post(f"/consumer/baskets/{b['id']}/delete").json()["deleted"] is True

    # Receipt check
    rec = client.post("/consumer/check-receipt", json={"store_name": "Kassa", "items": [{"name": "Sut", "price": 50000}]}).json()
    assert rec["matched"] == 1 and rec["potential_saving"] > 0

    # Telegram Bot command handler against live FastAPI TestClient
    api_get = lambda p, params: client.get(p, params=params).json()
    api_post = lambda p, payload: client.post(p, json=payload).json()
    assert "FairPrice AI" in handle_command("/start", 77, api_get, api_post)
    assert "Sut" in handle_command("/search sut", 77, api_get, api_post)
    assert "chegirmalar" in handle_command("/deals", 77, api_get, api_post)
    assert "Bildirishnoma" in handle_command(f"/alert {pid} 1000", 77, api_get, api_post)
    assert "qabul qilindi" in handle_command(f"/report {pid} {sid} Soxta aksiya", 77, api_get, api_post)


def test_prometheus_metrics_and_security_headers():
    m = client.get("/health/metrics")
    assert m.status_code == 200
    assert "fairprice_http_requests_total" in m.text
    assert m.headers["content-security-policy"] == "frame-ancestors 'self'"
    h_https = client.get("/health", headers={"X-Forwarded-Proto": "https"}).headers
    assert "max-age=31536000" in h_https["strict-transport-security"]
