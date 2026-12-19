import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ConsumerProductOffersResponse, InspectorCase } from "../api/types";
import { CaseDossier } from "../components/CaseDossier";
import { OtherStores } from "../components/OtherStores";
import { TRANSLATIONS } from "../i18n/translations";

function makeCase(overrides: Partial<InspectorCase> = {}): InspectorCase {
  return {
    id: "case_1",
    kind: "FAKE_DISCOUNT",
    severity: "FACT",
    productId: "p_milk",
    productName: "Sut 1 l",
    pack: "1 l",
    storeId: "s01",
    storeName: "Bozor24",
    summary: "Summary",
    history: [
      { ts: "2026-12-01T00:00:00Z", price: 12000 },
      { ts: "2026-12-02T00:00:00Z", price: 15000 },
    ],
    currentPrice: 15000,
    claimedOldPrice: 18000,
    preDiscountMin: 12000,
    preDiscountMinAt: "2026-12-01T00:00:00Z",
    discountStartedAt: "2026-12-02T00:00:00Z",
    windowDays: 30,
    termsLabel: "Oddiy xarid",
    coverageDays: 30,
    coverageReason: null,
    evidenceRows: [],
    noticeId: null,
    reviewDecision: null,
    pdfUrl: null,
    source: "demo",
    ...overrides,
  };
}

describe("OtherStores panel beneath graph (#3)", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renders offers from GET /consumer/products/{id}/offers inside CaseDossier chart column with signed delta, promo pills, highlights, and em dash fallbacks", async () => {
    const payload: ConsumerProductOffersResponse = {
      product: { id: "p_milk", unit: "L", qty: 1 },
      offers: [
        {
          offer_id: "p_milk|s01",
          store: { id: "s01", name: "Bozor24", rating: 4.5 },
          price: 15000,
          promo_verdict: "fake",
          rating: 4.5,
        },
        {
          offer_id: "p_milk|s09",
          store: { id: "s09", name: "OziqPlus", rating: null },
          price: 12000,
          promo_verdict: "real",
          rating: null,
        },
        {
          offer_id: "p_milk|s10",
          store: { id: "s10", name: "YashilSavat" },
          price: 16500,
          promo_verdict: "none",
        },
        {
          offer_id: "p_milk|s11",
          store: { id: "s11", name: "RizqMarket", rating: 4.2 },
          price: 13500,
          promo_verdict: "suspicious",
          rating: 4.2,
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      expect(String(input)).toBe("/consumer/products/p_milk/offers");
      return Response.json(payload);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <CaseDossier
        selectedCase={makeCase()}
        onDecision={vi.fn()}
        submittingId={null}
        feedbackMsg={null}
        lang="ru"
        t={TRANSLATIONS.ru}
      />,
    );

    const section = screen.getByRole("region", { name: TRANSLATIONS.ru.otherStores.sectionTag });
    expect(section.closest(".fp-col-chart")).not.toBeNull();

    await waitFor(() => {
      expect(within(section).getByText("OziqPlus")).toBeInTheDocument();
    });

    const rows = within(section).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4);

    // Sorted ascending by price: OziqPlus (12 000, lowest, real promo, missing rating -> —)
    expect(rows[0]).toHaveClass("fp-other-stores-row--lowest");
    expect(rows[0]).not.toHaveClass("fp-other-stores-row--current");
    expect(within(rows[0]).getByText(TRANSLATIONS.ru.otherStores.lowestBadge)).toBeInTheDocument();
    expect(within(rows[0]).getByText("12 000 сум")).toBeInTheDocument();
    expect(within(rows[0]).getByText("-3 000 сум (-20%)")).toBeInTheDocument();
    expect(within(rows[0]).getByText(TRANSLATIONS.ru.otherStores.promoReal)).toBeInTheDocument();
    expect(within(rows[0]).getByText("—")).toBeInTheDocument();

    // RizqMarket (13 500, suspicious, rating 4,2)
    expect(within(rows[1]).getByText("-1 500 сум (-10%)")).toBeInTheDocument();
    expect(within(rows[1]).getByText(TRANSLATIONS.ru.otherStores.promoSuspicious)).toBeInTheDocument();
    expect(within(rows[1]).getByText("4,2")).toBeInTheDocument();

    // Bozor24 (15 000, current case store, fake promo)
    expect(rows[2]).toHaveClass("fp-other-stores-row--current");
    expect(rows[2]).not.toHaveClass("fp-other-stores-row--lowest");
    expect(within(rows[2]).getByText(TRANSLATIONS.ru.otherStores.currentStoreBadge)).toBeInTheDocument();
    expect(within(rows[2]).getByText("0 сум (0%)")).toBeInTheDocument();
    expect(within(rows[2]).getByText(TRANSLATIONS.ru.otherStores.promoFake)).toBeInTheDocument();

    // YashilSavat (16 500, promo_verdict === "none" and absent rating -> two em dashes, positive signed delta)
    expect(within(rows[3]).getByText("+1 500 сум (+10%)")).toBeInTheDocument();
    expect(within(rows[3]).getAllByText("—")).toHaveLength(2);
  });

  it("handles missing productId, empty offers, and error + retry without fabricating data", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "Failed" }), { status: 503 }))
      .mockResolvedValueOnce(Response.json({ offers: [] }));
    vi.stubGlobal("fetch", fetchMock);

    const t = TRANSLATIONS.en;
    const { rerender } = render(<OtherStores selectedCase={makeCase({ productId: null })} lang="en" t={t} />);
    expect(screen.getByRole("status")).toHaveTextContent(t.otherStores.noProduct);
    expect(fetchMock).not.toHaveBeenCalled();

    rerender(<OtherStores selectedCase={makeCase({ productId: "p_oil" })} lang="en" t={t} />);
    expect(screen.getByRole("status")).toHaveTextContent(t.otherStores.loading);

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(t.otherStores.error);
    });

    fireEvent.click(screen.getByRole("button", { name: t.otherStores.retry }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(t.otherStores.empty);
    });
  });

  it("ignores stale responses when switching quickly between cases", async () => {
    let resolveFirst!: (res: Response) => void;
    const firstPromise = new Promise<Response>((resolve) => {
      resolveFirst = resolve;
    });

    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/p_first/")) return firstPromise;
      return Promise.resolve(
        Response.json({
          offers: [
            {
              offer_id: "p_second|s_two",
              store: { id: "s_two", name: "Fresh Store", rating: 4.9 },
              price: 20000,
              promo_verdict: "none",
              rating: 4.9,
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const t = TRANSLATIONS.uz;
    const { rerender } = render(
      <OtherStores selectedCase={makeCase({ id: "c1", productId: "p_first" })} lang="uz" t={t} />,
    );

    rerender(
      <OtherStores
        selectedCase={makeCase({ id: "c2", productId: "p_second", storeId: "s_two", currentPrice: 20000 })}
        lang="uz"
        t={t}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("Fresh Store")).toBeInTheDocument();
    });

    resolveFirst(
      Response.json({
        offers: [
          {
            offer_id: "p_first|s_stale",
            store: { id: "s_stale", name: "Stale Store", rating: 3.1 },
            price: 9000,
            promo_verdict: "fake",
            rating: 3.1,
          },
        ],
      }),
    );

    await waitFor(() => {
      expect(screen.getByText("Fresh Store")).toBeInTheDocument();
    });
    expect(screen.queryByText("Stale Store")).not.toBeInTheDocument();
  });
});
