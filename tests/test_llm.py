import json

import httpx

from ml import gen_explanations as ge
from ml import llm
from backend.app import demo_protocol as dp

V = {"id": "v_t", "kind": "PRICE_GOUGING", "store_name": "Store", "product_name": "Milk",
     "evidence": {"deviation_pct": 27.5}, "recommendation": {"action": "review"}}


def test_numbers_sign_dates_and_legal_claims():
    facts = {"price": 12500, "pct": 27.5, "at": "2026-12-02T12:00:00Z"}
    for value in ["12 500 UZS, 27,5%", "12,500 UZS", "2026-12-02", "12\u202f500"]:
        assert llm.grounded(value, facts)
    for value in ["12501 UZS", "-27.5%", "27.51%", "2027-12-02", "twenty UZS", "seller is guilty", "1e5", "NO_NOTICE_INCREASE"]:
        assert not llm.grounded(value, facts)


def test_no_keys_hash_resume_and_optional_pdf(tmp_path, monkeypatch):
    path = tmp_path / "exp.json"
    model = llm.Gemini(keys=[], transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError())))
    assert ge.generate([V], model, path)["unavailable"] == len(llm.LANGS)
    before = path.stat().st_mtime_ns
    assert ge.generate([V], model, path)["skipped"] == len(llm.LANGS)
    assert path.stat().st_mtime_ns == before
    assert ge.entry_for(V, "uz", path)["source"] == "template"
    assert not ge.entry_for({**V, "evidence": {"deviation_pct": 28}}, "uz", path)
    monkeypatch.setattr(dp, "entry_for", lambda *_: {"text": "Dalillarni solishtiring.", "source": "gemini"})
    assert "Tizim tushuntirishi (AI)" in dp.render_demo_html("v_2")
    monkeypatch.setattr(dp, "entry_for", lambda *_: {"text": "template", "source": "template"})
    assert "Tizim tushuntirishi (AI)" not in dp.render_demo_html("v_2")
    model.close()


def test_discovery_pagination_rotation_and_rejection(monkeypatch, tmp_path):
    events = []
    clock = [0]
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def transport(req):
        events.append((req.url.path, req.headers["x-goog-api-key"], clock[0]))
        if len(events) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        if req.method == "GET":
            if "pageToken" not in req.url.params:
                return httpx.Response(200, json={"models": [], "nextPageToken": "next"})
            return httpx.Response(200, json={"models": [{"name": "models/test-flash", "supportedGenerationMethods": ["generateContent"]}]})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({str(i): "Price is 999999 UZS." for i in range(3)})}]}}]})
    model = llm.Gemini(["test-a", "test-b"], httpx.MockTransport(transport))
    counts = ge.generate([V], model, tmp_path / "out.json")
    assert counts["rejected"] == len(llm.LANGS)
    assert events[0][1] != events[1][1] and events[1][2] >= 3
    assert events[-1][0].endswith("test-flash:generateContent")
    model.close()


def test_batch_numbers_are_validated_against_each_request():
    class Mock:
        def model(self):
            return "mock-flash"

        def describe_many(self, requests):
            return {"0": "Price 100 UZS.", "1": "Price 100 UZS."}

    requests = [{"facts": {"price": price}, "lang": "en", "fallback": "Check the observations.", "task": "Explain."}
                for price in (100, 200, 300)]
    outcomes = llm.narrative_many(Mock(), requests)
    assert [row[2] for row in outcomes] == ["generated", "rejected", "error"]
    assert outcomes[1][0] == requests[1]["fallback"]


def test_quota_cooldown_applies_to_the_entire_key_pool(monkeypatch):
    clock, events = [0.0], []
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def transport(req):
        events.append(clock[0])
        if len(events) == 1:
            return httpx.Response(429, json={"error": {"details": [{"retryDelay": "20s"}]}})
        return httpx.Response(200, json={"models": []})

    model = llm.Gemini(["test-a", "test-b"], httpx.MockTransport(transport))
    assert model.request("GET", "models") is None
    assert model.request("GET", "models") is None
    assert events == [0.0]
    clock[0] = 20
    assert model.request("GET", "models") == {"models": []}
    model.close()


def test_temporary_discovery_failure_can_recover(monkeypatch):
    clock, calls = [0.0], []
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))

    def transport(req):
        calls.append(req)
        if len(calls) <= 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"models": [{"name": "models/mock-flash", "supportedGenerationMethods": ["generateContent"]}]})

    model = llm.Gemini(["test"], httpx.MockTransport(transport))
    assert model.model() is None
    assert model.model() == "models/mock-flash"
    model.close()


def test_uzbek_idiomatic_bir_allowed_and_key_removal_does_not_skip():
    facts = {"pct": 10, "price": 15000}
    assert llm.grounded("Bir necha do'konda narx 10% oshgan.", facts)
    assert llm.grounded("Har bir taklif 15 000 so'm atrofida.", facts)
    assert not llm.grounded("Narx bir so'mga oshgan.", facts)

    seen = []

    def transport(req):
        key = req.headers["x-goog-api-key"]
        seen.append(key)
        if key == "bad-1":
            return httpx.Response(403)
        return httpx.Response(200, json={"ok": True})

    model = llm.Gemini(["bad-1", "good-2", "bad-3"], httpx.MockTransport(transport), interval=0)
    assert model.request("GET", "models") == {"ok": True}
    assert seen == ["bad-1", "good-2"]
    model.close()
