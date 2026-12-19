import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { DemoNotice, DemoViolation } from "../api/types";
import { MessagesTab, formatDeadlineCountdown } from "../components/MessagesTab";
import { TRANSLATIONS } from "../i18n/translations";
import { LANG_STORAGE_KEY } from "../i18n/useI18n";

function makeBundleFixtures(opts?: {
  emptyViolations?: boolean;
  insufficientHistory?: boolean;
}) {
  const history = opts?.insufficientHistory
    ? [{ ts: "2026-12-02T12:00:00Z", price: 71400 }]
    : Array.from({ length: 61 }, (_, i) => {
        const dayOffset = Math.floor(i / 2);
        const dt = new Date(Date.UTC(2026, 10, 2 + dayOffset, (i % 2) * 12, 0, 0));
        const price = i === 60 ? 71400 : i >= 50 ? 85300 : i === 3 ? 67800 : 68200;
        return { ts: dt.toISOString(), price };
      });

  const violations: DemoViolation[] = opts?.emptyViolations
    ? []
    : [
        {
          id: "v_2",
          kind: "FAKE_DISCOUNT",
          severity: "FACT",
          store_id: "demo_bozor",
          store_name: "Anor Savdo",
          product_id: "yog",
          product_name: "Kungaboqar yog'i",
          summary_uz: "Anor Savdo: soxta chegirma.",
          evidence: {
            pre_discount_min: 67800,
            pre_discount_min_at: "2026-11-04T00:00:00Z",
            claimed_old_price: 85300,
            discount_started_at: "2026-12-02T12:00:00Z",
            window_days: 30,
          },
          source: "demo",
        },
        {
          id: "v_9",
          kind: "PRICE_ANOMALY",
          severity: "SIGNAL",
          store_id: "demo_mini",
          store_name: "Mahalla Mini",
          product_id: "choy",
          product_name: "Qora choy",
          summary_uz: "Mahalla Mini: Qora choy narxi medianadan farq qiladi.",
          evidence: {
            price: 32500,
            median: 14800,
            deviation_pct: 119.6,
          },
          source: "demo",
        },
        {
          id: "v_sig",
          kind: "SYNC_INCREASE",
          severity: "SIGNAL",
          store_id: "demo_market",
          store_name: "Sabo Market",
          product_id: "shakar",
          product_name: "Shakar",
          summary_uz: "Bir vaqtda oshish.",
          evidence: {
            from: "2026-12-01T12:00:00Z",
            stores: ["demo_online", "demo_market", "demo_hyper"],
          },
          source: "demo",
        },
        {
          id: "v_egg",
          kind: "NO_NOTICE_INCREASE",
          severity: "FACT",
          store_id: "demo_bozor",
          store_name: "Anor Savdo",
          product_id: "p_tuxum",
          product_name: "Tuxum «Chorsu»",
          product_name_i18n: { uz: "Tuxum «Chorsu»", ru: "Яйца «Chorsu»", en: "Eggs «Chorsu»" },
          pack_i18n: { uz: "10 dona", ru: "10 шт.", en: "10 pcs" },
          summary_uz: "Anor Savdo: Tuxum «Chorsu» narxi oshgan.",
          evidence: { old_price: 14000, new_price: 16500, increase_pct: 17.9 },
          source: "demo",
        },
      ];

  const yogDetail = {
    id: "yog",
    name: "Kungaboqar yog'i",
    pack: "5 L",
    unit: "L",
    qty: 5,
    category: "Yog'",
    offers: [
      {
        store_id: "demo_bozor",
        store_name: "Anor Savdo",
        price: 71400,
        old_price: 85300,
        unit_price: 14280,
        unit: "L",
        badge: "FAKE_DISCOUNT",
        flags: ["FAKE_DISCOUNT"],
        verdict: {
          status: opts?.insufficientHistory ? "INSUFFICIENT_DATA" : "FACT",
          coverage: { days_observed: opts?.insufficientHistory ? 1 : 30 },
        },
        history,
      },
    ],
  };

  const shakarDetail = {
    id: "shakar",
    name: "Shakar",
    pack: "1 kg",
    unit: "kg",
    qty: 1,
    category: "Shakar",
    offers: [
      {
        store_id: "demo_market",
        store_name: "Sabo Market",
        price: 13700,
        old_price: null,
        unit_price: 13700,
        unit: "kg",
        badge: "SYNC_INCREASE",
        flags: ["SYNC_INCREASE"],
        verdict: { status: "SIGNAL", coverage: { days_observed: 30 } },
        history,
      },
    ],
  };

  const choyDetail = {
    id: "choy",
    name: "Qora choy",
    pack: "100 g",
    unit: "kg",
    qty: 0.1,
    category: "Choy",
    offers: [
      {
        store_id: "demo_mini",
        store_name: "Mahalla Mini",
        price: 32500,
        old_price: null,
        unit_price: 325000,
        unit: "kg",
        badge: "PRICE_ANOMALY",
        flags: ["PRICE_ANOMALY"],
        verdict: { status: "SIGNAL", coverage: { days_observed: 30 } },
        history,
      },
    ],
  };

  const pShakarDetail = {
    id: "p_shakar",
    name: "Shakar «Oltin Don»",
    name_i18n: { uz: "Shakar «Oltin Don»", ru: "Сахар «Oltin Don»", en: "Sugar «Oltin Don»" },
    pack: "5 kg",
    pack_i18n: { uz: "5 kg", ru: "5 кг", en: "5 kg" },
    category: "Shakar, tuz va tuxum",
    category_i18n: { uz: "Shakar, tuz va tuxum", ru: "Сахар, соль и яйца", en: "Sugar, salt & eggs" },
    brand: "Oltin Don",
    unit: "kg",
    qty: 5,
    offers: [
      {
        store_id: "demo_bozor",
        store_name: "Anor Savdo",
        price: 72000,
        old_price: null,
        unit_price: 14400,
        unit: "kg",
        badge: "OK",
        flags: [],
        verdict: { status: "NO_DISCOUNT", coverage: { days_observed: 30 } },
        history,
      },
    ],
  };

  const tuxumDetail = {
    id: "p_tuxum",
    name: "Tuxum «Chorsu»",
    name_i18n: { uz: "Tuxum «Chorsu»", ru: "Яйца «Chorsu»", en: "Eggs «Chorsu»" },
    pack: "10 dona",
    pack_i18n: { uz: "10 dona", ru: "10 шт.", en: "10 pcs" },
    category: "Shakar, tuz va tuxum",
    category_i18n: { uz: "Shakar, tuz va tuxum", ru: "Сахар, соль и яйца", en: "Sugar, salt & eggs" },
    brand: "Chorsu",
    unit: "dona",
    qty: 1,
    offers: [
      {
        store_id: "demo_bozor",
        store_name: "Anor Savdo",
        price: 16500,
        old_price: null,
        unit_price: 16500,
        unit: "dona",
        badge: "NO_NOTICE_INCREASE",
        flags: ["NO_NOTICE_INCREASE"],
        verdict: { status: "NO_DISCOUNT", coverage: { days_observed: 30 } },
        history,
      },
    ],
  };

  const notices = [
    {
      id: "n_6",
      kind: "COMMISSION",
      store_id: "demo_marketplace",
      store_name: "Bozor24",
      sender_type: "marketplace",
      synthetic_scenario: true,
      category: "Oziq-ovqat va asosiy tovarlar",
      product_id: null,
      product_name: null,
      old: 11,
      new: 14,
      unit: "%",
      reason: "Platforma xizmatlari kengaytirildi",
      submitted_at: "2026-12-02T11:00:00Z",
      effective_at: "2026-12-04T11:00:00Z",
      status: "PENDING",
      hours_left: 47.0,
      lead_hours: 48.0,
      unread: true,
    },
    {
      id: "n_2",
      kind: "PRICE",
      store_id: "demo_hyper",
      store_name: "Chorsu Giper",
      sender_type: "seller",
      synthetic_scenario: false,
      category: "Sut mahsulotlari",
      product_id: "sut",
      product_name: "Sut 2.5%",
      old: 10500,
      new: 11200,
      unit: "so'm",
      reason: "Xom ashyo",
      submitted_at: "2026-11-29T12:00:00Z",
      effective_at: "2026-11-30T12:00:00Z",
      status: "SUSPICIOUS",
      hours_left: null,
      lead_hours: 24.0,
      unread: true,
    },
    {
      id: "n_4759",
      kind: "COMMISSION",
      store_id: "demo_mall",
      store_name: "Ipak Yo‘li Mall",
      sender_type: "marketplace",
      synthetic_scenario: false,
      category: "Umumiy toifa",
      product_id: null,
      product_name: null,
      old: 11,
      new: 13,
      unit: "%",
      reason: "47:59 check",
      submitted_at: "2026-12-02T12:00:00Z",
      effective_at: "2026-12-04T11:59:00Z",
      status: "SUSPICIOUS",
      hours_left: null,
      lead_hours: 47.98,
      unread: true,
    },
    {
      id: "n_unknown",
      kind: "PRICE",
      store_id: "demo_bozor",
      store_name: "Anor Savdo",
      sender_type: "seller",
      synthetic_scenario: false,
      category: "Yog'",
      product_id: "yog",
      product_name: "Kungaboqar yog'i",
      old: 71400,
      new: 75000,
      unit: "so'm",
      reason: "Incomplete timestamp test",
      submitted_at: "",
      effective_at: "2026-12-05T12:00:00Z",
      status: "PENDING",
      hours_left: null,
      unread: false,
    },
    {
      id: "n_no_eff",
      kind: "PRICE",
      store_id: "demo_bozor",
      store_name: "Anor Savdo",
      sender_type: "seller",
      synthetic_scenario: false,
      category: "Yog'",
      product_id: "yog",
      product_name: "Kungaboqar yog'i",
      old: 71400,
      new: 74000,
      unit: "so'm",
      reason: "Missing effective_at test",
      submitted_at: "2026-12-01T12:00:00Z",
      effective_at: "",
      status: "PENDING",
      hours_left: null,
      unread: false,
    },
  ];

  return {
    meta: {
      source: "demo",
      now: "2026-12-02T12:00:00Z",
      history_days: 30,
      stores: [
        { id: "demo_bozor", name: "Anor Savdo", factor: 1.0 },
        { id: "demo_market", name: "Sabo Market", factor: 1.0 },
        { id: "demo_online", name: "Zarafshon Savdo", factor: 0.97 },
      ],
      marketplaces: [
        { id: "demo_marketplace", name: "Bozor24" },
        { id: "demo_mall", name: "Ipak Yo‘li Mall" },
      ],
    },
    violations,
    products: [yogDetail, shakarDetail, choyDetail, pShakarDetail, tuxumDetail],
    notices,
    commissions: {
      source: "demo",
      marketplaces: [
        { id: "demo_marketplace", name: "Bozor24" },
        { id: "demo_mall", name: "Ipak Yo‘li Mall" },
      ],
      history: { demo_marketplace: [{ at: "2026-11-22T12:00:00Z", rate: 11.0 }] },
      notices: notices.filter((n) => n.kind === "COMMISSION"),
    },
    index: {
      score: 87.5,
      offers: 56,
      clean_offers: 49,
      formula: "demo formula",
    },
    yogDetail,
    shakarDetail,
    choyDetail,
    pShakarDetail,
    tuxumDetail,
  };
}

function mockFetchWith(fx: ReturnType<typeof makeBundleFixtures>, fail = false) {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (fail) {
      return new Response(JSON.stringify({ detail: "Backend unreachable" }), { status: 503 });
    }
    if (url === "/demo/meta") return Response.json(fx.meta);
    if (url === "/demo/violations") return Response.json(fx.violations);
    if (url === "/demo/products") return Response.json(fx.products);
    if (url === "/demo/products/yog") return Response.json(fx.yogDetail);
    if (url === "/demo/products/shakar") return Response.json(fx.shakarDetail);
    if (url === "/demo/products/choy") return Response.json(fx.choyDetail);
    if (url === "/demo/products/p_shakar") return Response.json(fx.pShakarDetail);
    if (url === "/demo/products/p_tuxum") return Response.json(fx.tuxumDetail);
    if (url === "/demo/notices") return Response.json(fx.notices);
    if (url === "/demo/commissions") return Response.json(fx.commissions);
    if (url === "/demo/index") return Response.json(fx.index);
    if (url === "/demo/metrics") return new Response("Not Found", { status: 404 });
    return new Response("Not Found", { status: 404 });
  });
}

describe("Fair Price A3 Inspector Cabinet", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState({}, "", "/regulator/");
    document.documentElement.lang = "uz";
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders Fair Price tag logo, Anor Savdo showcase, and switches + persists uz/ru/en", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));

    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Oşirilgan narxdan çegirma" })).toBeInTheDocument();
    });

    expect(screen.getByText("FairPrice")).toBeInTheDocument();
    expect(screen.getByText("Sintetik ma’lumotlar")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b(DEMO|Демо|Demo)\b/);
    expect(screen.getAllByText(/Anor Savdo/).length).toBeGreaterThanOrEqual(1);
    expect(document.documentElement.lang).toBe("uz-Latn");
    expect(screen.getByText("71 400 söm")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /PDF protokolini yuklaş/i })).toHaveAttribute(
      "href",
      "/demo/violations/v_2/protocol.pdf",
    );

    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    expect(document.documentElement.lang).toBe("ru");
    expect(screen.getByText("Синтетические данные")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b(DEMO|Демо|Demo)\b/);
    expect(screen.getByRole("tab", { name: /Чат/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Скидка от завышенной цены" })).toBeInTheDocument();
    expect(screen.getByText("71 400 сум")).toBeInTheDocument();
    expect(window.localStorage.getItem(LANG_STORAGE_KEY)).toBe("ru");

    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "English" }));
    expect(document.documentElement.lang).toBe("en");
    expect(screen.getByText("Synthetic data")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b(DEMO|Демо|Demo)\b/);
    expect(screen.getByRole("tab", { name: /Messages/i })).toBeInTheDocument();
    expect(screen.getByText("71,400 UZS")).toBeInTheDocument();
    expect(screen.getAllByText("Dec 2").length).toBeGreaterThanOrEqual(2);

    unmount();
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Discount from inflated price" })).toBeInTheDocument();
    });
    expect(document.documentElement.lang).toBe("en");
  });

  it("renders Tashkent Deadline cards in Inbox for 48:00 on-time, 47:59 late, unknown submitted_at, and missing effective_at", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /Xabarlar/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: /Xabarlar/i }));
    expect(window.location.pathname).toBe("/regulator/messages");

    // Bozor24 n_6: effective 2026-12-04T11:00Z -> deadline 2026-12-02T11:00Z = 2-dekabr, 16:00 (Toşkent), exact 48:00 -> Öz vaqtida
    expect(screen.getAllByText(/Şartli ssenariy, real ma’lumot emas/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("2-dekabr, 16:00 (Toşkent)").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Öz vaqtida")).toBeInTheDocument();

    // Switch sender to Ipak Yo'li Mall -> n_4759: effective 2026-12-04T11:59Z -> deadline 2-dekabr, 16:59 (Toşkent), submitted 17:00 -> Keçikiş bilan
    fireEvent.click(screen.getByRole("button", { name: /Ipak Yo‘li Mall/i }));
    expect(screen.getByText("2-dekabr, 16:59 (Toşkent)")).toBeInTheDocument();
    expect(screen.getByText("Keçikiş bilan")).toBeInTheDocument();

    // Switch to RU to verify localized Tashkent Deadline card wording
    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    expect(screen.getByText("2 декабря, 16:59 (Ташкент)")).toBeInTheDocument();
    expect(screen.getByText("С опозданием")).toBeInTheDocument();

    // Switch back to UZ and check Anor Savdo -> missing submitted_at (unknown) + missing effective_at (no deadline)
    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Özbekça — yangi alifbo" }));
    fireEvent.click(screen.getByRole("button", { name: /Anor Savdo/i }));
    expect(screen.getByText("Holat noma’lum")).toBeInTheDocument();
    expect(screen.getByText("Dedlayn körsatilmagan")).toBeInTheDocument();

    // One-way inbox only: no reply message input
    expect(screen.queryByPlaceholderText(/reply|javob|ответ/i)).not.toBeInTheDocument();

    // Jump directly to linked Anor Savdo dossier card
    fireEvent.click(screen.getAllByRole("button", { name: /Iş kartasiga/i })[0]);
    expect(window.location.pathname).toBe("/regulator/cases/v_2");
  });

  it("supports Global Search across RU/UZ/EN, apostrophe variants, no-results, and keyboard selection", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("combobox")).toBeInTheDocument();
    });

    const search = screen.getByRole("combobox");

    // Apostrophe variant + lowercase search finds Kungaboqar yog'i case & notice
    fireEvent.change(search, { target: { value: "yog‘i" } });
    expect(screen.getAllByRole("option", { name: /Anor Savdo/i }).length).toBeGreaterThanOrEqual(1);

    // Russian query "бозор" finds Bozor24 notice n_6
    fireEvent.change(search, { target: { value: "бозор" } });
    expect(screen.getAllByRole("option", { name: /Bozor24/i }).length).toBeGreaterThanOrEqual(1);
    fireEvent.keyDown(search, { key: "Enter" });
    expect(window.location.pathname).toMatch(/^\/regulator\/(messages|commissions)/);

    // No-results state
    fireEvent.change(search, { target: { value: "not_existing_xyz" } });
    expect(screen.getByText("Heç narsa topilmadi")).toBeInTheDocument();
  });

  it("switches to SIGNAL case via queue and handles INSUFFICIENT_DATA honestly", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Oşirilgan narxdan çegirma" })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /SIGNAL.*Bir vaqtdagi narx kötarilişi/i }));
    expect(screen.getByRole("heading", { name: "Bir vaqtdagi narx kötarilişi" })).toBeInTheDocument();
    expect(screen.getByText("SIGNAL · qöşimça tekşiruv")).toBeInTheDocument();

    // Check PRICE_ANOMALY non-accusatory copy in uz/ru/en while FAKE_DISCOUNT remains intact
    fireEvent.click(screen.getByRole("button", { name: /SIGNAL.*Narx noodatiy oşgan · tekşiriş kerak/i }));
    expect(
      screen.getByRole("heading", { name: "Narx noodatiy oşgan · tekşiriş kerak" }),
    ).toBeInTheDocument();
    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    expect(screen.getByRole("heading", { name: "Необычный рост · стоит проверить" })).toBeInTheDocument();
    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "English" }));
    expect(
      screen.getByRole("heading", { name: "Unusual price increase · needs review" }),
    ).toBeInTheDocument();

    cleanup();
    window.localStorage.clear();
    const insufficientFx = makeBundleFixtures({ insufficientHistory: true });
    vi.stubGlobal("fetch", mockFetchWith(insufficientFx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Tasdiqlangan narx tarixi yetarli emas")).toBeInTheDocument();
    });
    expect(screen.getByText("MA’LUMOT YETARLI EMAS")).toBeInTheDocument();
  });

  it("renders empty and error states cleanly and keeps /metrics lazy until AI quality tab is opened", async () => {
    const fx = makeBundleFixtures({ emptyViolations: true });
    vi.stubGlobal("fetch", mockFetchWith(fx, true));

    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Server ma’lumotini yuklab bölmadi" })).toBeInTheDocument();
    });

    vi.stubGlobal("fetch", mockFetchWith(fx, false));
    fireEvent.click(screen.getByRole("button", { name: "Qayta uriniş" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Tekşiruv uçun holat topilmadi" })).toBeInTheDocument();
    });

    const fullFx = makeBundleFixtures();
    const fetchSpy = mockFetchWith(fullFx);
    vi.stubGlobal("fetch", fetchSpy);
    cleanup();
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "AI sifati" })).toBeInTheDocument();
    });
    expect(fetchSpy.mock.calls.some(([url]) => String(url) === "/demo/metrics")).toBe(false);

    fireEvent.click(screen.getByRole("tab", { name: "AI sifati" }));
    await waitFor(() => {
      expect(screen.getByText(/GET \/demo\/metrics → HTTP 404/i)).toBeInTheDocument();
    });
  });

  it("posts review action to /demo/notices/{id}/review from inbox", async () => {
    const fx = makeBundleFixtures();
    const reviewSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/demo/notices/n_6/review" && init?.method === "POST") {
        return Response.json({ ...fx.notices[0], status: "APPROVED", unread: false });
      }
      if (url === "/demo/meta") return Response.json(fx.meta);
      if (url === "/demo/violations") return Response.json(fx.violations);
      if (url === "/demo/products") return Response.json(fx.products);
      if (url === "/demo/products/yog") return Response.json(fx.yogDetail);
      if (url === "/demo/products/shakar") return Response.json(fx.shakarDetail);
      if (url === "/demo/products/choy") return Response.json(fx.choyDetail);
      if (url === "/demo/notices") return Response.json(fx.notices);
      if (url === "/demo/commissions") return Response.json(fx.commissions);
      if (url === "/demo/index") return Response.json(fx.index);
      return new Response("Not Found", { status: 404 });
    });
    vi.stubGlobal("fetch", reviewSpy);

    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /Xabarlar/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: /Xabarlar/i }));
    fireEvent.click(screen.getAllByRole("button", { name: "Tasdiqlaş" })[0]);

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith(
        "/demo/notices/n_6/review",
        expect.objectContaining({ method: "POST" }),
      );
    });
  });

  it("ticks live from Date.now(), resyncs on visibilitychange, stops at 00:00:00, and preserves status", () => {
    expect(formatDeadlineCountdown(2 * 86400_000 + 3 * 3600_000 + 4 * 60_000 + 5_000, "k")).toBe(
      "2 k 03:04:05",
    );
    expect(formatDeadlineCountdown(2 * 86400_000 + 3 * 3600_000 + 4 * 60_000 + 5_000, "д")).toBe(
      "2 д 03:04:05",
    );
    expect(formatDeadlineCountdown(2 * 86400_000 + 3 * 3600_000 + 4 * 60_000 + 5_000, "d")).toBe(
      "2d 03:04:05",
    );
    expect(formatDeadlineCountdown(-5000, "д")).toBe("00:00:00");

    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-03T10:00:00Z"));

    const notices: DemoNotice[] = [
      {
        id: "n_submitted_future",
        kind: "COMMISSION",
        store_id: "s01",
        store_name: "Bozor24",
        sender_type: "marketplace",
        product_id: null,
        product_name: null,
        old: 10,
        new: 12,
        unit: "%",
        reason: "5s countdown submitted notice",
        // effective - 48h = 2026-12-03T10:00:05Z -> 5s left from fake now
        submitted_at: "2026-12-03T09:59:00Z",
        effective_at: "2026-12-05T10:00:05Z",
        status: "PENDING",
        hours_left: 48.0,
        unread: true,
      },
      {
        id: "n_awaiting_short",
        kind: "PRICE",
        store_id: "s01",
        store_name: "Bozor24",
        sender_type: "seller",
        product_id: null,
        product_name: "Sut",
        old: 10000,
        new: 11000,
        unit: "so'm",
        reason: "3s countdown awaiting notice",
        // missing submitted_at + PENDING -> shows "Срок истёк" once elapsed
        submitted_at: "",
        effective_at: "2026-12-05T10:00:03Z",
        status: "PENDING",
        hours_left: null,
        unread: false,
      },
      {
        id: "n_corrupt_incomplete",
        kind: "PRICE",
        store_id: "s01",
        store_name: "Bozor24",
        sender_type: "seller",
        product_id: null,
        product_name: "Yog'",
        old: 20000,
        new: 22000,
        unit: "so'm",
        reason: "Incomplete timestamp with APPROVED status",
        submitted_at: "",
        effective_at: "2026-12-04T10:00:00Z",
        status: "APPROVED",
        hours_left: null,
        unread: false,
      },
      {
        id: "n_missing_eff",
        kind: "PRICE",
        store_id: "s01",
        store_name: "Bozor24",
        sender_type: "seller",
        product_id: null,
        product_name: "Tuz",
        old: 3000,
        new: 3500,
        unit: "so'm",
        reason: "No effective_at",
        submitted_at: "2026-12-01T10:00:00Z",
        effective_at: "",
        status: "PENDING",
        hours_left: null,
        unread: false,
      },
    ];

    const baseProps = {
      meta: {
        source: "demo",
        now: "2026-12-02T12:00:00Z",
        history_days: 30,
        stores: [{ id: "s01", name: "Bozor24" }],
        marketplaces: [{ id: "s01", name: "Bozor24" }],
      },
      notices,
      cases: [],
      selectedSenderId: "s01",
      highlightedNoticeId: null,
      readNoticeIds: new Set<string>(),
      onSelectSender: vi.fn(),
      onMarkRead: vi.fn(),
      onRefresh: vi.fn(async () => {}),
      refreshing: false,
      onReviewNotice: vi.fn(async () => {}),
      reviewingNoticeId: null,
      onJumpToCase: vi.fn(),
      onJumpToTab: vi.fn(),
    };

    const { container, rerender } = render(
      <MessagesTab {...baseProps} lang="ru" t={TRANSLATIONS.ru} />,
    );

    // No aria-live spam on thread, countdown explicitly aria-live="off"
    expect(container.querySelector(".fp-inbox-thread")).not.toHaveAttribute("aria-live", "polite");
    const countdownNodes = container.querySelectorAll(".fp-deadline-countdown");
    expect(countdownNodes).toHaveLength(3); // missing effective_at has no countdown
    countdownNodes.forEach((node) => expect(node).toHaveAttribute("aria-live", "off"));

    const nSubCard = container.querySelector("#notice-n_submitted_future")!;
    const nAwaitCard = container.querySelector("#notice-n_awaiting_short")!;
    const nCorruptCard = container.querySelector("#notice-n_corrupt_incomplete")!;
    const nMissingCard = container.querySelector("#notice-n_missing_eff")!;

    expect(nSubCard).toHaveTextContent("До дедлайна");
    expect(nSubCard).toHaveTextContent("00:00:05");
    expect(nSubCard).toHaveTextContent("В срок");
    expect(nAwaitCard).toHaveTextContent("До дедлайна");
    expect(nAwaitCard).toHaveTextContent("00:00:03");
    expect(nMissingCard).toHaveTextContent("Дедлайн не указан");
    expect(nMissingCard.querySelector(".fp-deadline-countdown")).toBeNull();

    // Advance 2 seconds -> exact 2s decrement
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(nSubCard).toHaveTextContent("00:00:03");
    expect(nAwaitCard).toHaveTextContent("00:00:01");

    // Simulate hidden tab sleep without timer ticks: jump wall clock +2s and dispatch visibilitychange
    act(() => {
      vi.setSystemTime(new Date("2026-12-03T10:00:04Z"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(nSubCard).toHaveTextContent("00:00:01");
    expect(nAwaitCard).toHaveTextContent("00:00:00");
    expect(nAwaitCard).toHaveTextContent("Срок истёк");
    // Corrupt/non-pending incomplete notice does NOT accuse as "Срок истёк"
    expect(nCorruptCard).not.toHaveTextContent("Срок истёк");
    expect(nCorruptCard).toHaveTextContent("Статус неизвестен");

    // Advance past submitted deadline -> stops at 00:00:00, preserves "В срок", does NOT replace with "Срок истёк"
    act(() => {
      vi.advanceTimersByTime(4000);
    });
    expect(nSubCard).toHaveTextContent("00:00:00");
    expect(nSubCard).toHaveTextContent("В срок");
    expect(nSubCard).not.toHaveTextContent("Срок истёк");

    // Verify UZ & EN wording on expired awaiting notice
    rerender(<MessagesTab {...baseProps} lang="uz" t={TRANSLATIONS.uz} />);
    expect(nAwaitCard).toHaveTextContent("Muddat tugagan");
    expect(nSubCard).toHaveTextContent("O‘z vaqtida");

    rerender(<MessagesTab {...baseProps} lang="en" t={TRANSLATIONS.en} />);
    expect(nAwaitCard).toHaveTextContent("Deadline passed");
    expect(nSubCard).toHaveTextContent("On time");
  });

  it("isolates sugar vs eggs in typed search, localizes RU/UZ/EN product names/packs, and opens catalog items without inventing cases", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("combobox")).toBeInTheDocument();
    });

    // Switch to RU and check queue & dossier display localized egg name/pack instead of Uzbek
    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    expect(screen.getAllByText(/Яйца «Chorsu» · 10 шт\./).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/Tuxum «Chorsu» · 10 dona/)).not.toBeInTheDocument();

    const search = screen.getByRole("combobox");
    for (const sugarQuery of ["shaka", "shakar", "сахар", "sugar"]) {
      fireEvent.change(search, { target: { value: sugarQuery } });
      const opts = screen.getAllByRole("option");
      expect(opts.some((el) => /Сахар «Oltin Don»/.test(el.textContent || ""))).toBe(true);
      expect(opts.some((el) => /(Яйца|Tuxum|Eggs)/.test(el.textContent || ""))).toBe(false);
    }

    // Select Sugar catalog item (0 cases) -> opens /regulator/products/p_shakar honestly without fake cases
    fireEvent.click(screen.getByRole("option", { name: /Сахар «Oltin Don»/ }));
    expect(window.location.pathname).toBe("/regulator/products/p_shakar");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Сахар «Oltin Don»" })).toBeInTheDocument();
    });
    expect(screen.getByText(/NORMAL · кейсов нет/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Открыть на витрине/i })).toHaveAttribute(
      "href",
      "/app/product/p_shakar",
    );

    // Search egg queries -> shows localized Eggs in RU and EN, never Sugar
    fireEvent.change(search, { target: { value: "яйца" } });
    let eggOpts = screen.getAllByRole("option");
    expect(eggOpts.some((el) => /Яйца «Chorsu» · 10 шт\./.test(el.textContent || ""))).toBe(true);
    expect(eggOpts.some((el) => /(Сахар|Shakar|Sugar)/.test(el.textContent || ""))).toBe(false);

    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "English" }));
    fireEvent.change(search, { target: { value: "eggs" } });
    eggOpts = screen.getAllByRole("option");
    expect(eggOpts.some((el) => /Eggs «Chorsu» · 10 pcs/.test(el.textContent || ""))).toBe(true);
    expect(eggOpts.some((el) => /(Сахар|Shakar|Sugar)/.test(el.textContent || ""))).toBe(false);
  });

  it("renders localized To storefront link-button in header preserving uz/ru/en language", async () => {
    const fx = makeBundleFixtures();
    vi.stubGlobal("fetch", mockFetchWith(fx));
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Vitrinaga" })).toBeInTheDocument();
    });

    const uzLink = screen.getByRole("link", { name: "Vitrinaga" });
    expect(uzLink).toHaveAttribute("href", "/app/");

    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    const ruLink = screen.getByRole("link", { name: "К витрине" });
    expect(ruLink).toHaveAttribute("href", "/app/");
    expect(window.localStorage.getItem("lang")).toBe("ru");

    fireEvent.click(document.querySelector(".language-picker summary")!);
    fireEvent.click(screen.getByRole("button", { name: "English" }));
    const enLink = screen.getByRole("link", { name: "To storefront" });
    expect(enLink).toHaveAttribute("href", "/app/");
    expect(window.localStorage.getItem("lang")).toBe("en");
  });
});
