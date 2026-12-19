"""Тесты валидации импорта прайс-листа (POST /demo/import/validate)."""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.demo import D
from backend.app.inspector_auth import MIN_PBKDF2_ITERATIONS, hash_password
from backend.app.main import app

_AUTH_HEADER = {"Authorization": "Basic " + base64.b64encode(b"inspector:test-pass").decode("ascii")}
client = TestClient(app, headers=_AUTH_HEADER)


@pytest.fixture(autouse=True)
def _inspector_auth(monkeypatch):
    monkeypatch.setenv("INSPECTOR_AUTH_USER", "inspector")
    monkeypatch.setenv(
        "INSPECTOR_AUTH_PASSWORD_HASH",
        hash_password("test-pass", iterations=MIN_PBKDF2_ITERATIONS, salt="testimportsalt"),
    )
    monkeypatch.delenv("INSPECTOR_AUTH_PASSWORD", raising=False)


def _clean_offer() -> tuple[str, str]:
    """Предложение без повышений и акций в истории: цену можно спокойно подставлять как «текущую»."""
    d = D()
    flagged = {(g["product_id"], g["store_id"]) for g in d["ground_truth"]}
    for key, o in d["offers"].items():
        pid, sid = key.split("|")
        if (pid, sid) not in flagged and not o["old_price"]:
            return pid, sid
    raise AssertionError("нет чистого предложения")


def _other_product(sid: str, pid: str) -> str:
    return next(k.split("|")[0] for k in D()["offers"] if k.endswith("|" + sid) and k.split("|")[0] != pid)


def _missing_pair() -> tuple[str, str]:
    """Магазин, который этот товар не продаёт (аптека s13 не торгует продуктами)."""
    pid = next(k.split("|")[0] for k in D()["offers"] if D()["offers"][k]["store_id"] != "s13")
    assert f"{pid}|s13" not in D()["offers"]
    return pid, "s13"


def test_valid_json_import_no_increase_and_no_mutation():
    d = D()
    before_offers = copy.deepcopy(d["offers"])
    before_notices = copy.deepcopy(d["notices"])
    pid, sid = _clean_offer()
    pid2 = _other_product(sid, pid)

    resp = client.post("/demo/import/validate", json={"store_id": sid, "rows": [
        {"product_id": pid, "price": d["offers"][f"{pid}|{sid}"]["prices"][-1], "date": "2026-12-02"},
        {"product_id": pid2, "price": d["offers"][f"{pid2}|{sid}"]["prices"][-1], "date": "2026-12-02T12:00:00Z"},
    ]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "demo"
    assert body["rows_total"] == 2 and body["rows_valid"] == 2
    assert body["errors"] == [] and body["increases"] == []
    assert d["offers"] == before_offers and d["notices"] == before_notices      # состояние не меняется


def test_valid_csv_import_detects_no_notice_increase():
    d = D()
    pid, sid = _clean_offer()
    old = d["offers"][f"{pid}|{sid}"]["prices"][-1]
    new = int(round(old * 1.15))
    pid2 = _other_product(sid, pid)
    old2 = d["offers"][f"{pid2}|{sid}"]["prices"][-1]
    csv_body = ("store_id,product_id,price,date\n"
                f"{sid},{pid},{new},2026-12-03\n"
                f"{sid},{pid2},{old2},2026-12-03\n")
    resp = client.post("/demo/import/validate", content=csv_body, headers={"Content-Type": "text/csv"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["rows_total"] == 2 and body["rows_valid"] == 2 and body["errors"] == []
    assert len(body["increases"]) == 1
    inc = body["increases"][0]
    assert (inc["product_id"], inc["old"], inc["new"]) == (pid, old, new)
    assert inc["pct"] >= 5.0 and inc["notice"] == "NO_NOTICE"


def test_increase_with_notice_ok_and_too_late(monkeypatch):
    d = D()
    # Будущее повышение с поданным уведомлением (за 48 ч до вступления в силу).
    n = next(n for n in d["notices"] if n["kind"] == "PRICE" and n["status"] == "PENDING")
    eff = datetime.fromisoformat(n["effective_at"].replace("Z", "+00:00"))
    target = int(n["new"])
    after, before = (eff + timedelta(days=1)).date().isoformat(), eff.date().isoformat()   # before = 00:00 того же дня

    r_ok = client.post("/demo/import/validate", json={
        "store_id": n["store_id"], "rows": [{"product_id": n["product_id"], "price": target, "date": after}]})
    assert r_ok.status_code == 200
    inc_ok = r_ok.json()["increases"]
    assert len(inc_ok) == 1 and inc_ok[0]["notice"] == "OK"

    # Новая цена замечена до заявленного начала: уведомление её ещё не покрывает.
    r_early = client.post("/demo/import/validate", json={
        "store_id": n["store_id"], "rows": [{"product_id": n["product_id"], "price": target, "date": before}]})
    assert r_early.status_code == 200
    assert r_early.json()["increases"][0]["notice"] == "NO_NOTICE"

    from copy import deepcopy

    from backend.app import demo_import

    late_data = deepcopy(d)
    late_notice = next(x for x in late_data["notices"] if x["id"] == n["id"])
    late_notice["submitted_at"] = (eff - timedelta(hours=24)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(demo_import, "D", lambda: late_data)
    resp = client.post("/demo/import/validate", json={
        "store_id": n["store_id"], "rows": [{"product_id": n["product_id"], "price": target, "date": after}]})
    assert resp.status_code == 200
    assert resp.json()["increases"][0]["notice"] == "TOO_LATE"


def test_invalid_rows_collected_in_errors_not_400():
    d = D()
    pid, sid = _clean_offer()
    cur = d["offers"][f"{pid}|{sid}"]["prices"][-1]
    mpid, msid = _missing_pair()

    resp = client.post("/demo/import/validate", json={"store_id": sid, "rows": [
        {"product_id": pid, "price": cur, "date": "2026-12-02"},
        {"product_id": "unknown_prod", "price": 10000, "date": "2026-12-02"},
        {"store_id": "unknown_store", "product_id": pid, "price": 10000, "date": "2026-12-02"},
        {"product_id": pid, "price": -500, "date": "2026-12-02"},
        {"product_id": pid, "price": 12.5, "date": "2026-12-02"},
        {"product_id": pid, "price": 10000, "date": "not-a-date"},
        {"store_id": msid, "product_id": mpid, "price": 5000, "date": "2026-12-02"},
    ]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["rows_total"] == 7 and body["rows_valid"] == 1
    assert len(body["errors"]) == 6
    assert [e["row"] for e in body["errors"]] == [2, 3, 4, 5, 6, 7]


def test_over_1000_rows_returns_413():
    pid, sid = _clean_offer()
    rows = [{"product_id": pid, "price": 4800, "date": "2026-12-02"}] * 1001
    assert client.post("/demo/import/validate", json={"store_id": sid, "rows": rows}).status_code == 413
    csv_lines = ["store_id,product_id,price,date"] + [f"{sid},{pid},4800,2026-12-02"] * 1001
    resp_csv = client.post("/demo/import/validate", content="\n".join(csv_lines), headers={"Content-Type": "text/csv"})
    assert resp_csv.status_code == 413


def test_import_rejects_oversized_body_and_invalid_utf8(monkeypatch):
    from backend.app import demo_import

    assert client.post("/demo/import/validate", content=b"\xff\xfe\xfd", headers={"Content-Type": "text/csv"}).status_code == 400
    monkeypatch.setattr(demo_import, "MAX_IMPORT_BYTES", 64)
    assert client.post("/demo/import/validate", content=b"x" * 100, headers={"Content-Type": "text/csv"}).status_code == 413
