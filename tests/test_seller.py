"""Do'kon portali: yuklash, tahlil, bazaga qo'shish, komissiya so'rovi, chat va qayta ishga tushganda tiklanish."""
import io

import pytest
from fastapi.testclient import TestClient

from backend.app import consumer, demo, seller
from backend.app.main import app
from demodata.generate import build

client = TestClient(app)
CSV = ("nom,tur,soni,narx,foiz\n"
       "Sut,oziq-ovqat,40,6100,11\n"
       "Telefon,elektronika,5,3300000,11\n"
       "Olxo'ri murabbo,,12,15000,11\n"        # katalogda yo'q: yangi tovar
       "Sut,oziq-ovqat,3,6000,11\n"            # takroriy
       ",oziq,1,1000,11\n"                     # nom yo'q
       "Non,oziq,10,abc,11\n")                 # narx noto'g'ri


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Global demo bazasini buzmaslik uchun: alohida nusxa, alohida saqlash papkasi, bo'sh holat."""
    monkeypatch.setattr(demo, "_D", build())
    monkeypatch.setattr(seller, "DATA_DIR", tmp_path)
    for name in ("UPLOADS", "SELLERS", "CHATS", "RATE_HITS"):
        monkeypatch.setattr(seller, name, {})
    monkeypatch.setattr(seller, "COMMITS", [])
    monkeypatch.setenv("INSPECTOR_AUTH_DISABLED", "1")
    consumer._index_for.cache_clear()
    yield
    consumer._index_for.cache_clear()


def up(text=CSV, name="Mening do'konim", filename="narx.csv"):
    return client.post("/seller/upload", files={"file": (filename, io.BytesIO(text.encode()), "text/csv")},
                       data={"store_name": name, "lang": "uz"})


def test_upload_analyses_rows_without_writing():
    stores_before = len(demo.D()["stores"])
    r = up()
    assert r.status_code == 200
    d = r.json()
    assert d["rows_total"] == 6 and d["rows_ok"] == 3 and d["rows_failed"] == 3 and d["commission_pct"] == 11.0
    by = {}
    for x in d["rows"]:
        if x["name"]:
            by.setdefault(x["name"], x)                              # takroriy qator birinchisini bosib ketmasin
    assert by["Sut"]["status"] == "matched" and by["Sut"]["match"]["product_id"] and by["Sut"]["market"]["stores"] >= 3
    assert by["Telefon"]["status"] == "matched" and by["Telefon"]["category"] == "electronics"
    assert by["Olxo'ri murabbo"]["status"] == "new" and by["Olxo'ri murabbo"]["category"] == "food"
    assert [x["error"] for x in d["rows"] if x["status"] == "invalid"].count("Takroriy tovar") == 1
    assert d["ai"]["text"] and d["synthetic"] is True
    assert len(demo.D()["stores"]) == stores_before            # yuklash bazaga yozmaydi


def test_upload_rejects_bad_input():
    assert client.post("/seller/upload", files={"file": ("a.txt", b"x", "text/plain")}, data={"store_name": "Do'kon"}).status_code == 400
    assert up(name="x").status_code == 422
    r = up("nom,soni\nSut,3\n")
    assert r.status_code == 400 and r.json()["detail"]["columns"] == ["price"]
    assert up("nom,narx\n").status_code == 400


def test_commit_makes_store_visible_in_xaridor_and_inspector():
    uid = up().json()["upload_id"]
    r = client.post("/seller/commit", json={"upload_id": uid})
    assert r.status_code == 200
    d = r.json()
    assert d["store_id"] == "s16" and d["offers_added"] == 3 and d["products_added"] == 1
    assert client.post("/seller/commit", json={"upload_id": uid}).status_code == 409
    assert any(s["id"] == "s16" and s["name"] == "Mening do'konim" for s in demo.D()["stores"])
    pid = next(k.split("|")[0] for k in demo.D()["offers"] if k.endswith("|s16") and k.startswith("p"))
    offers = client.get(f"/consumer/products/{pid}/offers").json()["offers"]
    assert any(o["store"]["id"] == "s16" for o in offers)                  # vitrinada ko'rinadi
    found = client.get("/consumer/search", params={"q": "olxo'ri"}).json()
    assert found["total"] >= 1                                              # yangi tovar ham qidiruvda
    assert [s["store_id"] for s in client.get("/seller/stores").json()] == ["s16"]


def test_commission_request_becomes_notice_with_48h_and_chat_works():
    uid = up().json()["upload_id"]
    sid = client.post("/seller/commit", json={"upload_id": uid}).json()["store_id"]
    assert client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 10, "reason": "Logistika qimmatlashdi"}).status_code == 400
    assert client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 13.5, "reason": "xx"}).status_code == 422
    r = client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 13.5, "reason": "Logistika qimmatlashdi"})
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    notice = next(n for n in client.get("/demo/notices").json() if n["id"] == r.json()["notice_id"])
    assert notice["kind"] == "COMMISSION" and notice["store_name"] == "Mening do'konim" and notice["new"] == 13.5
    chat = client.get(f"/seller/chat/{sid}").json()["messages"]
    assert chat and chat[0]["from"] == "seller"
    m = client.post(f"/seller/chat/{sid}", json={"from": "inspector", "text": "Hujjatlarni yuboring"})
    assert m.status_code == 200 and client.get(f"/seller/chat/{sid}").json()["messages"][-1]["from"] == "inspector"
    assert client.post(f"/seller/chat/{sid}", json={"from": "seller", "text": ""}).status_code == 422
    assert client.get("/seller/chat/s99").status_code == 404


def test_state_survives_restart(monkeypatch):
    """Server qayta ishga tushsa (yangi xotiradagi baza) do'kon, takliflar, so'rov va chat diskdan tiklanadi."""
    uid = up().json()["upload_id"]
    sid = client.post("/seller/commit", json={"upload_id": uid}).json()["store_id"]
    client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 13.5, "reason": "Logistika qimmatlashdi"})
    client.post(f"/seller/chat/{sid}", json={"from": "inspector", "text": "Qabul qilindi"})
    products_after = len(demo.D()["products"])
    # «qayta ishga tushish»: yangi bazadan qayta boshlash, xotiradagi holat bo'sh
    monkeypatch.setattr(demo, "_D", build())
    for name in ("SELLERS", "CHATS"):
        monkeypatch.setattr(seller, name, {})
    monkeypatch.setattr(seller, "COMMITS", [])
    consumer._index_for.cache_clear()
    assert all(s["id"] != sid for s in demo.D()["stores"])
    assert seller.restore() == 1
    assert any(s["id"] == sid for s in demo.D()["stores"]) and len(demo.D()["products"]) == products_after
    assert [s["store_id"] for s in client.get("/seller/stores").json()] == [sid]
    assert len(client.get(f"/seller/chat/{sid}").json()["messages"]) == 2
    assert any(n.get("seller_request") for n in demo.D()["notices"])
    assert seller.restore() == 0                                              # ikkinchi marta qo'shmaydi
    assert client.get("/consumer/search", params={"q": "olxo'ri"}).json()["total"] >= 1


def test_template_and_excel():
    t = client.get("/seller/template.csv")
    assert t.status_code == 200 and t.text.startswith("nom,tur,soni,narx,foiz")
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Nom", "Narx", "Soni", "Foiz"])
    ws.append(["Sut", 6100, 40, 11])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/seller/upload", files={"file": ("n.xlsx", buf.getvalue(), "application/octet-stream")},
                    data={"store_name": "Excel do'kon"})
    assert r.status_code == 200 and r.json()["rows_ok"] == 1 and r.json()["rows"][0]["status"] == "matched"


def _committed():
    uid = up().json()["upload_id"]
    return client.post("/seller/commit", json={"upload_id": uid}).json()["store_id"]


def test_store_offers_and_discount_check_rules():
    sid = _committed()
    offers = client.get(f"/seller/stores/{sid}/offers").json()
    assert len(offers) == 3 and all(o["price"] > 0 for o in offers)
    sut = next(o for o in offers if o["name"] == "Sut")
    price = sut["price"]                                                   # 6100: shu do'konning 30 kunlik minimumi
    base = {"store_id": sid, "product_id": sut["product_id"], "lang": "uz"}
    ok = client.post("/seller/discount-check", json={**base, "old_price": price, "new_price": price - 600}).json()
    assert ok["verdict"] == "ok" and ok["min_30d"] == price and ok["legit_discount_pct"] == ok["shown_discount_pct"] > 0
    fake = client.post("/seller/discount-check", json={**base, "old_price": price + 1900, "new_price": price - 100}).json()
    assert fake["verdict"] == "fake" and fake["recommended_old_price"] == price and fake["shown_discount_pct"] > fake["legit_discount_pct"]
    assert "soxta" in fake["text"] or fake["ai_mode"] == "gemini"
    none = client.post("/seller/discount-check", json={**base, "old_price": price, "new_price": price}).json()
    assert none["verdict"] == "no_discount"
    assert client.post("/seller/discount-check", json={**base, "old_price": 0, "new_price": 5}).status_code == 422
    assert client.post("/seller/discount-check", json={**base, "store_id": "s99", "old_price": 9, "new_price": 5}).status_code == 404
    assert client.post("/seller/discount-check", json={**base, "product_id": "p0001", "old_price": 9, "new_price": 5}).status_code == 404
    assert client.get("/seller/stores/s99/offers").status_code == 404


def test_seeded_store_discount_uses_real_history():
    """Haqiqiy soxta chegirma (FAKE_DISCOUNT) senariysidagi do'konda eski narx 30 kunlik minimumdan baland chiqadi."""
    g = next(x for x in demo.D()["ground_truth"] if x["scenario"] == "fake")
    o = demo.D()["offers"][f"{g['product_id']}|{g['store_id']}"]
    r = client.post("/seller/discount-check", json={"store_id": g["store_id"], "product_id": g["product_id"],
                                                    "old_price": o["old_price"], "new_price": o["prices"][-1]}).json()
    assert r["verdict"] == "fake" and r["old_price"] > r["min_30d"]


def test_ai_reply_draft_for_inspector():
    sid = _committed()
    generic = client.post(f"/seller/chat/{sid}/draft", json={"lang": "uz"}).json()
    assert generic["text"] and generic["facts"] == {}
    client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 13.5, "reason": "Logistika qimmatlashdi"})
    d = client.post(f"/seller/chat/{sid}/draft", json={"lang": "ru"}).json()
    assert d["facts"]["old_pct"] == 11.0 and d["facts"]["new_pct"] == 13.5 and d["facts"]["jump_pp"] == 2.5 and d["facts"]["peers"]
    assert d["text"] and d["mode"] in ("gemini", "simple")
    assert len(client.get(f"/seller/chat/{sid}").json()["messages"]) == 1           # faqat so'rov xabari; qoralama avtomatik yuborilmaydi
    assert client.post("/seller/chat/s99/draft").status_code == 404


def test_text_in_numeric_columns_is_an_error_not_silent_zero():
    d = up("nom,soni,narx,foiz\nSut,abc,6100,11\nNon,5,4000,x%\nTuxum,7,18000,11\n").json()
    by = {r["name"]: r for r in d["rows"]}
    assert by["Sut"]["status"] == "invalid" and "Soni" in by["Sut"]["error"]
    assert by["Non"]["status"] == "invalid" and "Foiz" in by["Non"]["error"]
    assert by["Tuxum"]["status"] == "matched" and by["Tuxum"]["qty"] == 7
    assert d["rows_ok"] == 1 and d["rows_failed"] == 2


def test_upload_summary_matches_the_table_counts():
    d = up().json()
    ok, matched = d["rows_ok"], sum(r["status"] == "matched" for r in d["rows"])
    new, bad = sum(r["status"] == "new" for r in d["rows"]), d["rows_failed"]
    assert d["ai"]["mode"] == "simple" and all(str(n) in d["ai"]["text"] for n in (ok, matched, new, bad))


def test_store_name_rejects_html_and_control_chars():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    c = TestClient(app)
    csv = b"nom,tur,soni,narx,foiz\nSut,oziq-ovqat,10,6000,11\n"
    for bad in ("<img src=x onerror=alert(1)>", "Do'kon>", "Ab\x07c"):
        r = c.post("/seller/upload", files={"file": ("a.csv", csv)}, data={"store_name": bad})
        assert r.status_code == 422, bad
    ok = c.post("/seller/upload", files={"file": ("a.csv", csv)}, data={"store_name": "Mahalla do'koni"})
    assert ok.status_code == 200


def test_security_headers_present():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    h = TestClient(app).get("/health").headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "SAMEORIGIN"
    assert "referrer-policy" in h


def test_inspector_only_seller_endpoints_require_auth(monkeypatch):
    sid = _committed()
    monkeypatch.delenv("INSPECTOR_AUTH_DISABLED", raising=False)
    monkeypatch.delenv("INSPECTOR_AUTH_USER", raising=False)
    # Seller messages stay open, but inspector impersonation and inspector AI drafts are denied (403)
    assert client.post(f"/seller/chat/{sid}", json={"from": "seller", "text": "Salom"}).status_code == 200
    assert client.post(f"/seller/chat/{sid}", json={"from": "inspector", "text": "Soxta"}).status_code == 403
    assert client.post(f"/seller/chat/{sid}/draft", json={"lang": "uz"}).status_code == 403


def test_number_parsing_matching_zero_commission_and_approval_sync():
    assert seller._number("12,500") == 12500.0
    assert seller._number("1,200,000.50") == 1200000.5
    assert seller._number("12.500") == 12500.0
    assert seller._number("12,5") == 12.5

    # False-positive token_set_ratio regression: juice/flavored products must NOT match base fruit/chocolate
    r = up("nom,tur,soni,narx,foiz\nOlma,oziq-ovqat,10,12000,0\nOlma sharbati,oziq-ovqat,10,15000,0\nSutli shokolad,oziq-ovqat,10,18000,0\n")
    assert r.status_code == 200
    d = r.json()
    by = {row["name"]: row for row in d["rows"]}
    assert by["Olma"]["status"] == "matched"
    assert by["Olma sharbati"]["status"] == "new"
    assert by["Sutli shokolad"]["status"] == "new"
    assert d["commission_pct"] == 0.0

    # 0% commission must be preserved (not overwritten by `or 10.0`)
    comm = client.post("/seller/commit", json={"upload_id": d["upload_id"]}).json()
    assert comm["commission_pct"] == 0.0
    sid = comm["store_id"]

    # Approving a seller commission request updates SELLERS[sid]["commission_pct"]
    req = client.post("/seller/commission-request", json={"store_id": sid, "new_pct": 5.0, "reason": "Xarajatlar oshdi"}).json()
    rev = client.post(f"/demo/notices/{req['notice_id']}/review", json={"decision": "confirm"})
    assert rev.status_code == 200
    assert next(s for s in client.get("/seller/stores").json() if s["store_id"] == sid)["commission_pct"] == 5.0


def test_seller_rate_limit_and_upload_eviction(monkeypatch):
    monkeypatch.setattr(seller, "MAX_UPLOADS", 3)
    for i in range(5):
        r = up("nom,narx\nSut,6100\n", name=f"Do'kon {i}")
        assert r.status_code == 200
    assert len(seller.UPLOADS) <= 3

    monkeypatch.setitem(seller.RATE_LIMITS, "commit", 1)
    uid = up("nom,narx\nSut,6100\n", name="Limit do'kon").json()["upload_id"]
    assert client.post("/seller/commit", json={"upload_id": uid}).status_code == 200
    assert client.post("/seller/commit", json={"upload_id": "u_other"}).status_code == 429
