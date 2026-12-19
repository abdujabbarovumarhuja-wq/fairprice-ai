"""Демо-платформа: сценарии генератора (420 товаров × 15 магазинов) и /demo/* API."""
import base64
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import main as app_main
from backend.app.demo import D
from backend.app.inspector_auth import MIN_PBKDF2_ITERATIONS, hash_password
from demodata.generate import build

_AUTH_HEADER = {"Authorization": "Basic " + base64.b64encode(b"inspector:test-pass").decode("ascii")}
client = TestClient(app_main.app, headers=_AUTH_HEADER)


@pytest.fixture(autouse=True)
def _inspector_auth(monkeypatch):
    monkeypatch.setenv("INSPECTOR_AUTH_USER", "inspector")
    monkeypatch.setenv(
        "INSPECTOR_AUTH_PASSWORD_HASH",
        hash_password("test-pass", iterations=MIN_PBKDF2_ITERATIONS, salt="testdemosalt01"),
    )
    monkeypatch.delenv("INSPECTOR_AUTH_PASSWORD", raising=False)


def _scenario(name: str) -> list[tuple]:
    return [(g["product_id"], g["store_id"]) for g in D()["ground_truth"] if g["scenario"] == name]


def _expected_violations(data: dict) -> set[tuple]:
    out = set()
    for g in data["ground_truth"]:
        for kind in g["kinds"]:
            out.add((kind, g["product_id"], None if kind == "SYNC_INCREASE" else g["store_id"]))
    return out


def test_generator_is_deterministic():
    a, b = build(), build()
    key = next(iter(a["offers"]))
    assert a["offers"][key]["prices"] == b["offers"][key]["prices"]
    assert [v["kind"] for v in a["violations"]] == [v["kind"] for v in b["violations"]]
    assert a["ground_truth"] == b["ground_truth"]


def test_volumes():
    d = D()
    assert len(d["products"]) == 420 and len(d["stores"]) == 15 and len(d["marketplaces"]) == 4
    assert 1800 <= len(d["offers"]) <= 3500
    assert all(len(o["prices"]) == 61 for o in d["offers"].values())
    per_product = {}
    for key in d["offers"]:
        per_product[key.split("|")[0]] = per_product.get(key.split("|")[0], 0) + 1
    assert all(3 <= n <= 10 for n in per_product.values())


def test_detection_matches_ground_truth_exactly():
    """Лист ответов: все заложенные нарушения найдены, честные предложения не обвинены (precision и recall = 1)."""
    d = D()
    found = {(v["kind"], v["product_id"], v["store_id"]) for v in d["violations"]}
    assert found == _expected_violations(d)


def test_every_scenario_kind_is_present_and_verdicts_are_right():
    d = D()
    kinds = {v["kind"] for v in d["violations"]}
    assert {"FAKE_DISCOUNT", "NO_NOTICE_INCREASE", "NOTICE_TOO_LATE", "SYNC_INCREASE", "PRICE_ANOMALY",
            "PRICE_GOUGING", "NO_NOTICE_COMMISSION"} <= kinds
    assert all(v["severity"] == "SIGNAL" for v in d["violations"] if v["kind"] == "PRICE_GOUGING")
    for pid, sid in _scenario("fake"):
        assert d["offers"][f"{pid}|{sid}"]["verdict"]["status"] == "FACT"
    for pid, sid in _scenario("honest"):
        o = d["offers"][f"{pid}|{sid}"]
        assert o["old_price"] and o["verdict"]["status"] == "NORMAL"          # честная скидка
    ok_notices = [n for n in d["notices"] if n["kind"] == "PRICE" and n["status"] == "APPROVED"]
    late_notices = [n for n in d["notices"] if n["kind"] == "PRICE" and n["status"] == "SUSPICIOUS"]
    assert len(ok_notices) == 30 and len(late_notices) == 15
    assert all(o["verdict"]["coverage"] is None or o["verdict"]["coverage"]["days_observed"] == 30.0
               for o in d["offers"].values())


def test_every_record_marked_demo():
    d = D()
    assert d["source"] == "demo"
    assert all(v["source"] == "demo" for v in d["violations"])
    assert all(n["source"] == "demo" for n in d["notices"])


def test_api_products_and_basket():
    r = client.get("/demo/products").json()
    assert len(r) == 420 and all(p["source"] == "demo" for p in r)
    pid, sid = _scenario("fake")[0]
    one = client.get(f"/demo/products/{pid}").json()
    assert any(o["store_id"] == sid and o["badge"] == "FAKE_DISCOUNT" for o in one["offers"])
    assert len(one["offers"][0]["history"]) == 61
    assert one["image"].startswith("/consumer/img/")
    ids = [p["id"] for p in r[:6]]
    b = client.get("/demo/basket", params={"items": ",".join(ids)}).json()
    assert b["stores"] == sorted(b["stores"], key=lambda t: t["total"])
    assert client.get("/demo/basket", params={"items": "nope"}).status_code == 404
    assert client.get("/demo/products", params={"q": "sut"}).json()


def test_product_names_and_image_slugs():
    from demodata.generate import IMAGE_ALIASES, image_slug

    assert image_slug("Kungaboqar yog'i") == "kungaboqar-yogi" and image_slug("Wi-Fi router") == "wi-fi-router"
    assert image_slug("Paratsetamol") == "paratsetamol"
    names = [p[1] for p in D()["products"]]
    assert all("«" not in n and n.strip() for n in names)                  # brendsiz, oddiy nom: «Sut»
    assert len(set(D()["images"].values())) == 182                         # 182 ta asosiy tovar
    # старый короткий файл (yog.jpg) подхватывается через псевдоним
    pid = next(p[0] for p in D()["products"] if p[1].startswith("Kungaboqar yog'i"))
    assert client.get(f"/demo/products/{pid}").json()["image"] == "/consumer/img/yog.jpg"
    assert IMAGE_ALIASES["kungaboqar-yogi"] == "yog"


def test_unit_price_only_for_food():
    non_food = [p for p in D()["products"] if p[6] in {"Telefonlar", "Vitaminlar", "Tashqi vositalar"}]
    assert non_food and all(p[3] in ("dona", "pack") and p[4] == 1 for p in non_food)   # техника — штука, лекарства — упаковка (решение AI)


def test_products_without_photo_get_placeholder(tmp_path, monkeypatch):
    from backend.app import demo

    # Проверяем отсутствие фото независимо от полноты каталога в репозитории.
    (tmp_path / "sut.jpg").write_bytes((demo._IMG_DIR / "sut.jpg").read_bytes())
    monkeypatch.setattr(demo, "_IMG_DIR", tmp_path)
    imgs = {p["image"] for p in client.get("/demo/products").json()}
    assert imgs == {"/consumer/img/placeholder.svg", "/consumer/img/sut.jpg"}


def test_api_notices_flow():
    n_comm = len(client.get("/demo/notices", params={"kind": "COMMISSION"}).json())
    assert n_comm == 3
    pid, sid = next(k.split("|") for k in D()["offers"])
    late = client.post("/demo/notices", json={"kind": "PRICE", "store_id": sid, "product_id": pid,
                                              "old": 16500, "new": 18000, "reason": "test",
                                              "effective_at": "2026-12-03T00:00:00Z"}).json()
    assert late["status"] == "SUSPICIOUS" and late["recommendation"]["action"] == "review"
    ok = client.post("/demo/notices", json={"kind": "PRICE", "store_id": sid, "product_id": pid,
                                            "old": 16500, "new": 18000, "reason": "test"}).json()
    assert ok["status"] == "PENDING" and ok["hours_left"] == 48.0
    done = client.post(f"/demo/notices/{ok['id']}/review", json={"decision": "reject", "comment": "x"}).json()
    assert done["status"] == "REJECTED"
    assert client.post("/demo/notices", json={"kind": "PRICE", "store_id": sid, "product_id": "zzz",
                                              "old": 1, "new": 2, "reason": "t"}).status_code == 400


def test_api_violations_cartels_index():
    assert any(v["kind"] == "FAKE_DISCOUNT" for v in client.get("/demo/violations").json())
    assert len(client.get("/demo/cartels").json()) == 8
    idx = client.get("/demo/index").json()
    assert 0 < idx["score"] < 100 and idx["source"] == "demo"
    assert len(client.get("/demo/commissions").json()["history"]) == 4


def test_evidence_of_each_kind():
    d = D()
    by_kind: dict[str, list[dict]] = {}
    for v in d["violations"]:
        by_kind.setdefault(v["kind"], []).append(v)
    for v in by_kind["NOTICE_TOO_LATE"]:
        ev = v["evidence"]
        assert ev["lead_hours"] in (12, 24, 36) and ev["rule_basis"] == "PROPOSED_48H"
        assert any(n["id"] == ev["notice_id"] for n in d["notices"])
    for v in by_kind["SYNC_INCREASE"]:
        assert len(v["evidence"]["stores"]) == 3
    assert by_kind["NO_NOTICE_COMMISSION"][0]["evidence"]["old"] == 8.0
    assert all(v["recommendation"]["text"] for v in d["violations"])
    approved = next(n for n in d["notices"] if n["status"] == "APPROVED" and n["kind"] == "PRICE")
    assert "48 soat" in approved["recommendation"]["text"]


def test_api_notice_boundary_invalid_dates_and_non_increases():
    now = datetime.fromisoformat(client.get("/demo/meta").json()["now"].replace("Z", "+00:00"))
    pid, sid = next(k.split("|") for k in D()["offers"])
    good = {"kind": "PRICE", "store_id": sid, "product_id": pid, "old": 100, "new": 110, "reason": "test"}
    for changes in ({"new": 90}, {"new": 100}, {"effective_at": "bad"},
                    {"effective_at": "2026-12-04T12:00:00"},
                    {"effective_at": (now-timedelta(seconds=1)).isoformat()}):
        assert client.post("/demo/notices", json={**good, **changes}).status_code == 400
    at = now + timedelta(hours=48)
    exact = client.post("/demo/notices", json={**good, "effective_at": at.isoformat()}).json()
    late = client.post("/demo/notices", json={**good, "effective_at": (at-timedelta(seconds=1)).isoformat()}).json()
    assert exact["status"] == "PENDING" and exact["hours_left"] == 48
    assert late["status"] == "SUSPICIOUS" and "47.9 soat" in late["recommendation"]["text"]


def test_matching_a_late_notice_does_not_touch_another_pending_notice():
    from datetime import timezone

    from demodata.generate import _match_notice

    at = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    change = {"at": at, "previous_at": at-timedelta(hours=12), "old": 100, "new": 110}
    late = {"id": "late", "old": 100, "new": 110, "submitted_at": at-timedelta(hours=24),
            "effective_at": at, "status": "PENDING"}
    future = dict(late, id="future", effective_at=at+timedelta(days=2))
    assert _match_notice(change, [late, future])["result"] == "TOO_LATE"
    assert late["status"] == "SUSPICIOUS" and future["status"] == "PENDING"
    assert "recommendation" not in future


def test_metrics_endpoint_scores_detection_against_ground_truth():
    """/demo/metrics: precision и recall по «листу ответов» синтетической базы; закрыт авторизацией; /metrics остаётся 404."""
    d = D()
    r = client.get("/demo/metrics")
    assert r.status_code == 200
    m = r.json()
    assert m["synthetic"] is True and m["labeled"] == len(d["violations"]) == 205
    assert m["precision"] == m["recall"] == m["f1"] == m["f1_5"] == 1.0
    assert sum(k["expected"] for k in m["by_kind"]) == m["labeled"]
    assert all(x["method"] and 0 <= x["f1"] <= 1 for x in m["matching"])
    assert TestClient(app_main.app).get("/demo/metrics").status_code in (401, 403)
    assert client.get("/metrics").status_code == 404


def test_metrics_include_robustness_and_sensitivity():
    """Оценка устойчивости: другие случайные базы и сдвиг порогов (ml/evaluate.py); пороги стоят на плато."""
    ev = client.get("/demo/metrics").json()["evaluation"]
    assert ev and ev["synthetic"] is True
    micro = ev["robustness"]["micro"]
    assert len(ev["robustness"]["seeds"]) == 10 and micro["precision"] >= 0.99 and micro["recall"] >= 0.99
    sens = {s["threshold"]: s for s in ev["sensitivity"]}
    cur = next(p for p in sens["OUTLIER_MIN_DEV_PCT"]["points"] if p["current"])
    far = next(p for p in sens["OUTLIER_MIN_DEV_PCT"]["points"] if p["value"] == 30)
    assert cur["precision"] == cur["recall"] == 1.0 and far["recall"] < 0.9      # порог сдвинут далеко: качество падает
    # Regression: INCREASE_MIN_PCT and SYNC_MIN_STORES sweeps must actually vary detection when thresholds move far
    inc_high = next(p for p in sens["INCREASE_MIN_PCT"]["points"] if p["value"] == 12)
    sync_high = next(p for p in sens["SYNC_MIN_STORES"]["points"] if p["value"] == 5)
    assert inc_high["recall"] < 1.0 and sync_high["recall"] < 1.0
    assert ev["grounding"]["total"] == ev["grounding"]["gemini"] + ev["grounding"]["template"] > 0
