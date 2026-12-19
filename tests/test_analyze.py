from datetime import datetime, timedelta, timezone

from ml.analyze import analyze, check_discount_arithmetic, check_historical_30d

T0 = datetime(2026, 12, 2, 11, 0)


def snap(h, price, old=None, **kw):
    return {"ts": T0 + timedelta(hours=h), "price": price, "old_price": old, **kw}


def comparable_snap(h, price, old=None, seller_id="uzum:s1", sku_id="uzum:sku1", terms="standard", **kw):
    return snap(h, price, old, seller_id=seller_id, sku_id=sku_id, terms=terms, **kw)


def test_real_iphone_case_installment_no_false_fact():
    # Тестовый пример на основе мока карточки Uzum: 12 399 000, зачёркнуто 18 500 000, рассрочка 4 628 960 × 3.
    r = analyze([snap(0, 12_399_000, 18_500_000, installment_monthly=4_628_960, installment_months=3,
                      stock_left=98, in_carts=95)], shown_discount_pct=33)
    assert r["status"] == "INSUFFICIENT_DATA"
    codes = [x["code"] for x in r["reasons"]]
    assert "INSTALLMENT_MARKUP" in codes
    e = next(x for x in r["reasons"] if x["code"] == "INSTALLMENT_MARKUP")
    assert e["layer"] == "E"
    assert e["severity"] == "INFO"
    assert e["evidence"]["monthly"] == 4_628_960
    assert e["evidence"]["months"] == 3
    assert e["evidence"]["total"] == 13_886_880
    assert e["evidence"]["known_payments_sum"] == 13_886_880
    assert e["evidence"]["is_full_cost"] is False
    assert e["evidence"]["price"] == 12_399_000
    assert e["evidence"]["base_price_type"] == "regular"
    assert e["evidence"]["overpay"] == 1_487_880
    assert e["evidence"]["overpay_pct"] == 12.0
    assert e["evidence"]["terms_complete"] is False
    assert set(e["evidence"]["missing_terms"]) == {"down_payment", "fees", "contract_terms", "zero_pct_claimed"}
    assert e["evidence"]["affects_status"] is False
    assert "ma'lum to'lovlar yig'indisi" in e["text"]
    assert "13 886 880" in e["text"]
    assert "+1 487 880" in e["text"]
    assert "+12%" in e["text"]
    assert "to'liq qiymat emas" in e["text"]


def test_installment_does_not_change_final_status():
    # NORMAL остаётся NORMAL при наличии рассрочки; card_price не подменяет обычную цену в слое E.
    r_normal = analyze([snap(0, 12_399_000, card_price=11_500_000,
                             installment_monthly=4_628_960, installment_months=3)])
    assert r_normal["status"] == "NORMAL"
    assert r_normal["reasons"][0]["code"] == "INSTALLMENT_MARKUP"
    assert r_normal["reasons"][0]["evidence"]["overpay"] == 1_487_880

    # SIGNAL остаётся SIGNAL и идёт выше INFO.
    r_signal = analyze(
        [snap(0, 12_399_000, 18_500_000, installment_monthly=4_628_960, installment_months=3)],
        market_prices=[12_000_000, 12_500_000, 13_000_000],
    )
    assert r_signal["status"] == "SIGNAL"
    assert [x["severity"] for x in r_signal["reasons"]] == ["SIGNAL", "INFO"]

    # FACT остаётся FACT (из-за арифметики слоя A) и идёт выше INFO.
    r_fact = analyze([snap(0, 12_399_000, 18_500_000, installment_monthly=4_628_960, installment_months=3)],
                     shown_discount_pct=50)
    assert r_fact["status"] == "FACT"
    assert [x["severity"] for x in r_fact["reasons"]] == ["FACT", "INFO"]

    # Полные условия рассрочки отмечаются явно, но также не меняют статус.
    r_complete = analyze([snap(
        0, 10_000_000, installment_monthly=3_800_000, installment_months=3,
        installment_terms={"down_payment": 0, "fees": 0, "contract_terms": "3m", "zero_pct_claimed": True},
    )])
    assert r_complete["status"] == "NORMAL"
    assert r_complete["reasons"][0]["evidence"]["terms_complete"] is True
    assert r_complete["reasons"][0]["evidence"]["is_full_cost"] is True
    assert r_complete["reasons"][0]["evidence"]["missing_terms"] == []


def test_pct_mismatch_and_no_discount_independent_of_history():
    r = analyze([snap(0, 900, 1000)], shown_discount_pct=50)
    assert r["status"] == "FACT"
    assert [x["code"] for x in r["reasons"]] == ["PCT_MISMATCH"]

    r = analyze([snap(0, 1000, 1000)])
    assert r["status"] == "FACT"
    assert [x["code"] for x in r["reasons"]] == ["NO_REAL_DISCOUNT"]

    # Арифметика проверяется отдельно, даже если дата начала скидки неизвестна и нет сопоставимости.
    arith = check_discount_arithmetic(snap(0, 900, 1000), shown_discount_pct=50)
    assert [x.code for x in arith] == ["PCT_MISMATCH"]
    assert check_historical_30d([snap(0, 800), snap(2, 900, 1000)]) == []


def test_historical_fact_valid_within_30_days():
    start = T0
    # Граница ровно 30 дней до начала скидки (-720 ч) должна включаться.
    snaps = [
        comparable_snap(-720, 4_000_000, snapshot_id="test_snap_1", snapshot_ref="test://snap/1"),
        comparable_snap(-24, 4_200_000, snapshot_id="test_snap_2"),
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ]
    r = analyze(snaps)
    assert r["status"] == "FACT"
    reason = r["reasons"][0]
    assert reason["layer"] == "A"
    assert reason["code"] == "OLD_ABOVE_PRE_DISCOUNT_MIN"
    assert reason["severity"] == "FACT"
    assert reason["evidence"]["pre_discount_min"] == 4_000_000
    assert reason["evidence"]["pre_discount_min_snapshot_id"] == "test_snap_1"
    assert reason["evidence"]["pre_discount_min_snapshot_ref"] == "test://snap/1"
    assert reason["evidence"]["claimed_old_price"] == 6_500_000
    assert reason["evidence"]["discount_started_at"] == start.isoformat()
    assert reason["evidence"]["discount_start_confirmed"] is True
    assert reason["evidence"]["seller_id"] == "uzum:s1"
    assert reason["evidence"]["sku_id"] == "uzum:sku1"
    assert reason["evidence"]["terms"] == "standard"
    assert "test_snap_1" in reason["text"]
    assert "4 000 000" in reason["text"]
    assert "sotilgan" not in reason["text"]
    assert "narxda qayd etilgan" in reason["text"]

    # Проверка передачи discount_started_at и discount_start_confirmed через kwarg + UTC ISO-строку с Z.
    start_utc = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    r_utc = analyze(
        [
            {"ts": "2026-11-15T10:00:00Z", "price": 4_100_000, "seller_id": "s1", "sku_id": "k1",
             "terms": {"pay": "cash"}, "sha256": "test_sha_pre"},
            {"ts": "2026-12-02T10:00:00Z", "price": 3_990_000, "old_price": 6_500_000,
             "seller_id": "s1", "sku_id": "k1", "terms": {"pay": "cash"}},
        ],
        discount_started_at=start_utc.isoformat().replace("+00:00", "Z"),
        discount_start_confirmed=True,
    )
    assert r_utc["status"] == "FACT"
    assert r_utc["reasons"][0]["code"] == "OLD_ABOVE_PRE_DISCOUNT_MIN"
    assert r_utc["reasons"][0]["evidence"]["pre_discount_min_snapshot_ref"] == "test_sha_pre"


def test_historical_no_fact_when_date_not_explicitly_confirmed():
    start = T0
    # Дата передана в снимке, но discount_start_confirmed не задан -> исторический FACT запрещён.
    r_omitted_snap = analyze([
        comparable_snap(-24, 4_000_000, snapshot_id="test_snap_pre"),
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start),
    ])
    assert r_omitted_snap["status"] == "INSUFFICIENT_DATA"
    assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r_omitted_snap["reasons"]]

    # Дата передана через kwarg, но discount_start_confirmed не задан -> исторический FACT запрещён.
    r_omitted_kw = analyze(
        [
            comparable_snap(-24, 4_000_000),
            comparable_snap(4, 3_990_000, 6_500_000),
        ],
        discount_started_at=start,
    )
    assert r_omitted_kw["status"] == "INSUFFICIENT_DATA"
    assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r_omitted_kw["reasons"]]

    # Небулевое или False значение подтверждения не принимается.
    for flag in (False, "yes", 1):
        r_bad_flag = analyze([
            comparable_snap(-24, 4_000_000),
            comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=flag),
        ])
        assert r_bad_flag["status"] == "INSUFFICIENT_DATA"
        assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r_bad_flag["reasons"]]


def test_historical_no_fact_when_snapshot_older_than_30_days():
    start = T0
    # На 1 секунду старше 30 дней и на 31 день старше — не попадает в окно.
    snaps = [
        {"ts": start - timedelta(days=31), "price": 3_500_000, "seller_id": "uzum:s1", "sku_id": "uzum:sku1", "terms": "standard"},
        {"ts": start - timedelta(days=30, seconds=1), "price": 3_800_000, "seller_id": "uzum:s1", "sku_id": "uzum:sku1", "terms": "standard"},
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ]
    r = analyze(snaps)
    assert r["status"] != "FACT"
    assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r["reasons"]]


def test_historical_no_fact_at_or_after_discount_start():
    start = T0
    snaps = [
        comparable_snap(0, 3_500_000),      # ровно в момент начала (не строго до)
        comparable_snap(2, 3_600_000),      # после начала скидки
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ]
    r = analyze(snaps)
    assert r["status"] != "FACT"
    assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r["reasons"]]


def test_historical_no_fact_when_discount_start_unknown():
    # Первый замеченный дисконт внутри окна без подтверждённого discount_started_at не доказывает дату.
    snaps_transition = [
        comparable_snap(0, 4_000_000),
        comparable_snap(2, 4_000_000),
        comparable_snap(4, 3_990_000, 6_500_000),
    ]
    r_transition = analyze(snaps_transition)
    assert r_transition["status"] != "FACT"
    assert "OLD_ABOVE_PRE_DISCOUNT_MIN" not in [x["code"] for x in r_transition["reasons"]]


def test_historical_no_fact_when_sku_seller_or_terms_differ_or_missing():
    start = T0
    # Другой SKU
    r_sku = analyze([
        comparable_snap(-24, 4_000_000, sku_id="uzum:other_sku"),
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ])
    assert r_sku["status"] != "FACT"

    # Другой продавец
    r_seller = analyze([
        comparable_snap(-24, 4_000_000, seller_id="uzum:other_seller"),
        comparable_snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ])
    assert r_seller["status"] != "FACT"

    # Другие условия
    r_terms = analyze([
        comparable_snap(-24, 4_000_000, terms="pickup_only"),
        comparable_snap(4, 3_990_000, 6_500_000, terms="delivery_included",
                        discount_started_at=start, discount_start_confirmed=True),
    ])
    assert r_terms["status"] != "FACT"

    # Неизвестные поля сопоставимости (отсутствуют seller_id / sku_id / terms)
    r_missing = analyze([
        snap(-24, 4_000_000),
        snap(4, 3_990_000, 6_500_000, discount_started_at=start, discount_start_confirmed=True),
    ])
    assert r_missing["status"] != "FACT"


def test_market_signal():
    r = analyze([snap(0, 3_990_000, 6_500_000)], market_prices=[3_900_000, 4_100_000, 4_200_000])
    assert r["status"] == "SIGNAL"
    assert r["reasons"][0]["code"] == "OLD_ABOVE_MARKET_MAX"
    assert r["market"]["max"] == 4_200_000


def test_frozen_counters():
    snaps = [snap(h * 3, 100, 150, stock_left=98, in_carts=95) for h in range(10)]  # 27 часов
    r = analyze(snaps, market_prices=[100, 110])
    codes = [x["code"] for x in r["reasons"]]
    assert "STOCK_FROZEN" in codes and "CARTS_FROZEN" in codes


def test_active_discount_without_confirmed_30d_history_stays_insufficient():
    # Даже после >24 ч (10 дней) наблюдения активная скидка без подтверждённой 30-дневной истории -> INSUFFICIENT_DATA.
    r_over_24h = analyze([snap(0, 100, 150), snap(240, 100, 150)])
    assert r_over_24h["coverage"]["days_observed"] == 10.0
    assert r_over_24h["status"] == "INSUFFICIENT_DATA"

    # Рыночные цены сами по себе (без срабатывания слоя B) не заменяют историю.
    r_market_1 = analyze([snap(0, 100, 120)], market_prices=[110, 130])
    assert r_market_1["status"] == "INSUFFICIENT_DATA"
    r_market_48h = analyze([snap(0, 100, 120), snap(48, 100, 120)], market_prices=[110, 130])
    assert r_market_48h["status"] == "INSUFFICIENT_DATA"

    # Подтверждённая дата начала есть, но история покрывает только 10 дней (< 30) до начала скидки -> INSUFFICIENT_DATA.
    r_partial_10d = analyze([
        comparable_snap(-240, 130),
        comparable_snap(4, 100, 120, discount_started_at=T0, discount_start_confirmed=True,
                        history_complete_confirmed=True),
    ])
    assert r_partial_10d["status"] == "INSUFFICIENT_DATA"

    # Два снимка на границах 30-дневного окна (-720 ч и -24 ч) с разрывом 29 дней -> INSUFFICIENT_DATA, не NORMAL.
    boundary_only = [
        comparable_snap(-720, 120),
        comparable_snap(-24, 125),
        comparable_snap(4, 100, 120, discount_started_at=T0, discount_start_confirmed=True),
    ]
    assert analyze(boundary_only)["status"] == "INSUFFICIENT_DATA"
    assert analyze(boundary_only, history_complete_confirmed=True)["status"] == "INSUFFICIENT_DATA"

    # Даже с большим разрывом (-720 ч и -24 ч) подлинный контрпример всё ещё даёт FACT.
    boundary_counterexample = [
        comparable_snap(-720, 120),
        comparable_snap(-24, 110, snapshot_id="test_gap_pre"),
        comparable_snap(4, 100, 120, discount_started_at=T0, discount_start_confirmed=True),
    ]
    assert analyze(boundary_counterexample)["status"] == "FACT"

    # Плотная непрерывная история за 30 дней (шаг 24 ч) без history_complete_confirmed=True остаётся INSUFFICIENT_DATA.
    dense_snaps = [comparable_snap(-h, 120) for h in range(720, 0, -24)]
    dense_snaps.append(comparable_snap(4, 100, 120, discount_started_at=T0, discount_start_confirmed=True))
    assert analyze(dense_snaps)["status"] == "INSUFFICIENT_DATA"

    # При непрерывном 30-дневном окне И явном history_complete_confirmed=True без нарушений -> NORMAL.
    assert analyze(dense_snaps, history_complete_confirmed=True)["status"] == "NORMAL"


def test_insufficient_and_normal():
    assert analyze([snap(0, 100, 150)])["status"] == "INSUFFICIENT_DATA"
    assert analyze([snap(0, 100)])["status"] == "NORMAL"
    assert analyze([snap(0, 100, 120)], market_prices=[110, 130])["status"] == "INSUFFICIENT_DATA"


def test_mixed_historical_fact_and_installment_info():
    snaps = [
        {
            "snapshot_id": "101",
            "snapshot_ref": "test://snapshots/101",
            "ts": "2026-11-15T10:00:00Z",
            "price": 4_000_000,
            "seller_id": "uzum:test_seller_1",
            "sku_id": "uzum:9000011",
            "terms": "test_standard",
        },
        {
            "ts": "2026-12-02T10:00:00Z",
            "price": 3_990_000,
            "old_price": 6_500_000,
            "installment_monthly": 1_489_600,
            "installment_months": 3,
            "seller_id": "uzum:test_seller_1",
            "sku_id": "uzum:9000011",
            "terms": "test_standard",
        },
    ]
    r = analyze(
        snaps,
        shown_discount_pct=39,
        discount_started_at="2026-12-01T00:00:00Z",
        discount_start_confirmed=True,
    )
    assert r["status"] == "FACT"
    assert len(r["reasons"]) == 2
    a_reason, e_reason = r["reasons"]
    assert a_reason["layer"] == "A"
    assert a_reason["code"] == "OLD_ABOVE_PRE_DISCOUNT_MIN"
    assert a_reason["severity"] == "FACT"
    assert a_reason["evidence"]["pre_discount_min"] == 4_000_000
    assert a_reason["evidence"]["pre_discount_min_at"] == "2026-11-15T10:00:00+00:00"
    assert a_reason["evidence"]["pre_discount_min_snapshot_id"] == "101"
    assert a_reason["evidence"]["pre_discount_min_snapshot_ref"] == "test://snapshots/101"
    assert "narxda qayd etilgan" in a_reason["text"]
    assert "sotilgan" not in a_reason["text"]

    assert e_reason["layer"] == "E"
    assert e_reason["code"] == "INSTALLMENT_MARKUP"
    assert e_reason["severity"] == "INFO"
    assert e_reason["evidence"]["affects_status"] is False
    assert e_reason["evidence"]["known_payments_sum"] == 4_468_800
    assert e_reason["evidence"]["overpay"] == 478_800
    assert e_reason["evidence"]["overpay_pct"] == 12.0
    assert e_reason["evidence"]["is_full_cost"] is False
    assert e_reason["evidence"]["terms_complete"] is False

    # Без подтверждённого начала скидки (слой A не срабатывает) рассрочка сама по себе не даёт FACT.
    r_no_confirm = analyze(snaps, shown_discount_pct=39)
    assert r_no_confirm["status"] == "INSUFFICIENT_DATA"
    assert [(x["layer"], x["severity"]) for x in r_no_confirm["reasons"]] == [("E", "INFO")]


def test_layer_f_uses_counter_span_and_ignores_zero_counters():
    from ml.analyze import layer_b, layer_f

    # 10 snaps in 90 minutes with stock_left=500 + 1 old snap without stock_left must NOT trigger STOCK_FROZEN.
    burst = [snap(-720, 10_000)] + [snap(i / 6, 10_000, stock_left=500, in_carts=0) for i in range(10)]
    assert layer_f(burst) == []

    # Even over 30h, zero stock / zero carts is not frozen scarcity pressure.
    zeros = [snap(h * 3, 10_000, stock_left=0, in_carts=0) for h in range(12)]
    assert layer_f(zeros) == []

    # layer_b ignores non-positive market prices without ZeroDivisionError.
    assert layer_b([snap(0, 10_000, 15_000)], [0, -100]) == []
