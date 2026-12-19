import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchDemoNotices,
  loadInspectorBundle,
  loadOptionalMetrics,
  loadProductDetail,
  submitCaseDecision,
  submitNoticeReview,
  type InspectorBundle,
  type MetricsProbeResult,
} from "./api/client";
import { buildInspectorCases } from "./api/mappers";
import type { InspectorCase } from "./api/types";
import { CaseDossier, CaseQueue } from "./components/CaseDossier";
import { GlobalSearch } from "./components/GlobalSearch";
import { HeaderBar } from "./components/HeaderBar";
import { isNoticeUnread, MessagesTab } from "./components/MessagesTab";
import { NavBar } from "./components/NavBar";
import { NoticeToast, type ActiveNoticeToast } from "./components/NoticeToast";
import { ProductCatalogView } from "./components/ProductCatalogView";
import { AiQualityTab, CommissionsTab, OverviewTab, StoresTab } from "./components/SecondaryTabs";
import { type NavTab } from "./i18n/translations";
import { useI18n } from "./i18n/useI18n";
import { parseRoute, pushAppRoute } from "./router";
import { buildSearchIndex, type SearchResult } from "./search";

type LoadPhase = "loading" | "ready" | "error";

const READ_NOTICES_KEY = "fairprice.inspector.readNotices";
const LOCAL_DECISIONS_KEY = "fairprice.inspector.decisions";

function loadLocalDecisions(): Record<string, "confirm" | "reject"> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(LOCAL_DECISIONS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out: Record<string, "confirm" | "reject"> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (v === "confirm" || v === "reject") out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

function saveLocalDecisions(decisions: Record<string, "confirm" | "reject">): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(LOCAL_DECISIONS_KEY, JSON.stringify(decisions));
  } catch {
    // ignore restricted storage
  }
}

function loadReadSet(): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(READ_NOTICES_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? new Set(parsed.map(String)) : new Set();
  } catch {
    return new Set();
  }
}

function saveReadSet(ids: ReadonlySet<string>): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(READ_NOTICES_KEY, JSON.stringify(Array.from(ids)));
  } catch {
    // ignore restricted storage
  }
}

function resolveInitialRoute() {
  if (typeof window === "undefined") {
    return {
      tab: "cases" as NavTab,
      caseId: null as string | null,
      senderId: null as string | null,
      productId: null as string | null,
    };
  }
  const parsed = parseRoute(window.location.pathname);
  const queryCase = new URLSearchParams(window.location.search).get("case");
  return {
    tab: parsed.tab,
    caseId: parsed.caseId ?? queryCase,
    senderId: parsed.senderId,
    productId: parsed.productId,
  };
}

export function App() {
  const { lang, t, setLang } = useI18n();
  const initialRoute = useMemo(resolveInitialRoute, []);
  const [phase, setPhase] = useState<LoadPhase>("loading");
  const [errorDetail, setErrorDetail] = useState<string>("");
  const [bundle, setBundle] = useState<InspectorBundle | null>(null);
  const [activeTab, setActiveTab] = useState<NavTab>(initialRoute.tab);
  const [selectedId, setSelectedId] = useState<string | null>(initialRoute.caseId);
  const [selectedSenderId, setSelectedSenderId] = useState<string | null>(initialRoute.senderId);
  const [selectedProductId, setSelectedProductId] = useState<string | null>(initialRoute.productId);
  const [highlightedNoticeId, setHighlightedNoticeId] = useState<string | null>(null);
  const [readNoticeIds, setReadNoticeIds] = useState<Set<string>>(loadReadSet);
  const [filter, setFilter] = useState<"ALL" | "FACT" | "SIGNAL" | "INSUFFICIENT_DATA">("ALL");
  const [localDecisions, setLocalDecisions] = useState<Record<string, "confirm" | "reject">>(loadLocalDecisions);
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [reviewingNoticeId, setReviewingNoticeId] = useState<string | null>(null);
  const [refreshingNotices, setRefreshingNotices] = useState(false);
  const [feedbackById, setFeedbackById] = useState<Record<string, string>>({});
  const [metricsState, setMetricsState] = useState<MetricsProbeResult>({ status: "idle" });
  const [activeToast, setActiveToast] = useState<ActiveNoticeToast | null>(null);
  const seenNoticeIdsRef = useRef<Set<string> | null>(null);
  const inFlightPollRef = useRef(false);
  const readNoticeIdsRef = useRef(readNoticeIds);
  readNoticeIdsRef.current = readNoticeIds;
  const toastTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
    };
  }, []);

  const fetchAll = useCallback(async () => {
    setPhase("loading");
    setErrorDetail("");
    try {
      const data = await loadInspectorBundle();
      if (!mountedRef.current) return;
      seenNoticeIdsRef.current = new Set(data.notices.map((n) => n.id));
      setBundle(data);
      setPhase("ready");
    } catch (err) {
      if (!mountedRef.current) return;
      setErrorDetail(err instanceof Error ? err.message : String(err));
      setPhase("error");
    }
  }, []);

  useEffect(() => {
    void fetchAll();
  }, [fetchAll]);

  useEffect(() => {
    const onPopState = () => {
      const next = parseRoute(window.location.pathname);
      setActiveTab(next.tab);
      setSelectedId(next.caseId);
      setSelectedSenderId(next.senderId);
      setSelectedProductId(next.productId);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    if (activeTab !== "ai_quality") return;
    let cancelled = false;
    setMetricsState({ status: "loading" });
    void loadOptionalMetrics().then((res) => {
      if (!cancelled) setMetricsState(res);
    });
    return () => {
      cancelled = true;
    };
  }, [activeTab]);

  const markNoticeRead = useCallback((noticeId: string) => {
    setReadNoticeIds((prev) => {
      if (prev.has(noticeId)) return prev;
      const next = new Set(prev);
      next.add(noticeId);
      saveReadSet(next);
      return next;
    });
  }, []);

  const handleTabChange = useCallback(
    (tab: NavTab) => {
      setActiveTab(tab);
      setSelectedProductId(null);
      const param = tab === "cases" ? selectedId : tab === "messages" ? selectedSenderId : null;
      pushAppRoute(tab, param, null);
    },
    [selectedId, selectedSenderId],
  );

  const handleSelectCase = useCallback((id: string) => {
    setActiveTab("cases");
    setSelectedProductId(null);
    setSelectedId(id);
    pushAppRoute("cases", id, null);
  }, []);

  const handleSelectSender = useCallback((senderId: string) => {
    setActiveTab("messages");
    setSelectedProductId(null);
    setSelectedSenderId(senderId);
    setHighlightedNoticeId(null);
    pushAppRoute("messages", senderId, null);
  }, []);

  const syncNoticesUpdate = useCallback((latest: InspectorBundle["notices"]) => {
    setBundle((prev) =>
      prev
        ? {
            ...prev,
            notices: latest,
            commissions: {
              ...prev.commissions,
              notices: latest.filter((n) => n.kind === "COMMISSION"),
            },
          }
        : prev,
    );
  }, []);

  const handleRefreshNotices = useCallback(async () => {
    setRefreshingNotices(true);
    try {
      const latest = await fetchDemoNotices();
      if (!mountedRef.current) return;
      const seen = seenNoticeIdsRef.current ?? new Set<string>();
      for (const n of latest) seen.add(n.id);
      seenNoticeIdsRef.current = seen;
      syncNoticesUpdate(latest);
    } finally {
      if (mountedRef.current) setRefreshingNotices(false);
    }
  }, [syncNoticesUpdate]);

  const showNoticeToast = useCallback((toast: ActiveNoticeToast) => {
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    setActiveToast(toast);
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = null;
      if (mountedRef.current) setActiveToast(null);
    }, 8000);
  }, []);

  const dismissNoticeToast = useCallback(() => {
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
      toastTimerRef.current = null;
    }
    setActiveToast(null);
  }, []);

  const handleOpenToast = useCallback(
    (toast: ActiveNoticeToast) => {
      dismissNoticeToast();
      setActiveTab("messages");
      setSelectedProductId(null);
      setSelectedSenderId(toast.notice.store_id);
      setHighlightedNoticeId(toast.notice.id);
      pushAppRoute("messages", toast.notice.store_id, null);
    },
    [dismissNoticeToast],
  );

  const pollNotices = useCallback(async () => {
    if (inFlightPollRef.current) return;
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
    inFlightPollRef.current = true;
    try {
      const latest = await fetchDemoNotices();
      if (!mountedRef.current) return;
      const seen = seenNoticeIdsRef.current;
      if (!seen) {
        seenNoticeIdsRef.current = new Set(latest.map((n) => n.id));
        syncNoticesUpdate(latest);
        return;
      }
      const unseen = latest.filter((n) => !seen.has(n.id));
      for (const n of latest) seen.add(n.id);
      syncNoticesUpdate(latest);

      const notifyCandidates = unseen.filter(
        (n) =>
          !readNoticeIdsRef.current.has(n.id) &&
          n.unread !== false &&
          n.status !== "APPROVED" &&
          n.status !== "REJECTED",
      );
      if (notifyCandidates.length > 0) {
        const newest = notifyCandidates[0];
        showNoticeToast({ notice: newest, extraCount: notifyCandidates.length - 1 });
      }
    } catch {
      // Transient polling errors must not clear unread state or previous notices
    } finally {
      inFlightPollRef.current = false;
    }
  }, [showNoticeToast, syncNoticesUpdate]);

  useEffect(() => {
    if (phase !== "ready") return;
    let intervalId: number | null = null;

    const clearPollInterval = () => {
      if (intervalId !== null) {
        window.clearInterval(intervalId);
        intervalId = null;
      }
    };

    const startPollInterval = () => {
      clearPollInterval();
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      intervalId = window.setInterval(() => {
        void pollNotices();
      }, 10_000);
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        clearPollInterval();
      } else {
        void pollNotices();
        startPollInterval();
      }
    };

    startPollInterval();
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      clearPollInterval();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [phase, pollNotices]);

  const cases: InspectorCase[] = useMemo(() => {
    if (!bundle) return [];
    return buildInspectorCases(bundle, lang).map((c) => ({
      ...c,
      reviewDecision: localDecisions[c.id] ?? c.reviewDecision,
    }));
  }, [bundle, lang, localDecisions]);

  const selectedCase = useMemo(() => {
    if (cases.length === 0) return null;
    if (selectedId) {
      const found = cases.find((c) => c.id === selectedId);
      if (found) return found;
    }
    return cases[0];
  }, [cases, selectedId]);

  const selectedProduct = useMemo(() => {
    if (!bundle || !selectedProductId) return null;
    return (
      bundle.productDetails[selectedProductId] ??
      bundle.products.find((p) => p.id === selectedProductId) ??
      null
    );
  }, [bundle, selectedProductId]);

  useEffect(() => {
    const pid = selectedProductId || selectedCase?.productId;
    if (!bundle || !pid || bundle.productDetails[pid]) return;
    let cancelled = false;
    void loadProductDetail(pid).then((detail) => {
      if (cancelled) return;
      setBundle((prev) =>
        prev
          ? {
              ...prev,
              productDetails: { ...prev.productDetails, [pid]: detail },
            }
          : prev,
      );
    }).catch(() => {
      // Keep summary card intact if detail fails temporarily
    });
    return () => {
      cancelled = true;
    };
  }, [bundle, selectedCase?.productId, selectedProductId]);

  const unreadMessagesCount = useMemo(() => {
    if (!bundle) return 0;
    return bundle.notices.filter((n) => isNoticeUnread(n, readNoticeIds)).length;
  }, [bundle, readNoticeIds]);

  const searchItems = useMemo(() => {
    if (!bundle) return [];
    return buildSearchIndex(bundle, cases, t, lang);
  }, [bundle, cases, t, lang]);

  const handleSelectSearchResult = useCallback(
    (item: SearchResult) => {
      if (item.kind === "product" && item.routeProductId) {
        setActiveTab("cases");
        setSelectedProductId(item.routeProductId);
        pushAppRoute("cases", null, item.routeProductId);
      } else if (item.routeTab === "cases") {
        setActiveTab("cases");
        setSelectedProductId(null);
        setSelectedId(item.routeParamId ?? null);
        pushAppRoute("cases", item.routeParamId ?? null, null);
      } else if (item.routeTab === "messages") {
        setActiveTab("messages");
        setSelectedProductId(null);
        setSelectedSenderId(item.routeParamId ?? null);
        setHighlightedNoticeId(item.highlightNoticeId ?? null);
        pushAppRoute("messages", item.routeParamId ?? null, null);
      } else {
        setActiveTab(item.routeTab);
        setSelectedProductId(null);
        pushAppRoute(item.routeTab, null, null);
      }
    },
    [],
  );

  const handleDecision = useCallback(
    async (item: InspectorCase, decision: "confirm" | "reject") => {
      setSubmittingId(item.id);
      try {
        if (item.noticeId) {
          const updatedNotice = await submitNoticeReview(item.noticeId, decision);
          markNoticeRead(updatedNotice.id);
          setBundle((prev) =>
            prev
              ? {
                  ...prev,
                  notices: prev.notices.map((n) => (n.id === updatedNotice.id ? updatedNotice : n)),
                  commissions: {
                    ...prev.commissions,
                    notices: prev.commissions.notices.map((n) =>
                      n.id === updatedNotice.id ? updatedNotice : n,
                    ),
                  },
                }
              : prev,
          );
          setFeedbackById((prev) => ({
            ...prev,
            [item.id]: decision === "confirm" ? t.actions.confirmedNotice : t.actions.rejectedNotice,
          }));
        } else {
          void submitCaseDecision(item.id, decision);
          setFeedbackById((prev) => ({
            ...prev,
            [item.id]: decision === "confirm" ? t.actions.confirmedLocal : t.actions.rejectedLocal,
          }));
        }
        setLocalDecisions((prev) => {
          const next = { ...prev, [item.id]: decision };
          saveLocalDecisions(next);
          return next;
        });
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        setFeedbackById((prev) => ({
          ...prev,
          [item.id]: `${t.actions.actionError}: ${msg}`,
        }));
      } finally {
        setSubmittingId(null);
      }
    },
    [markNoticeRead, t.actions],
  );

  const handleNoticeReview = useCallback(
    async (noticeId: string, decision: "confirm" | "reject") => {
      setReviewingNoticeId(noticeId);
      try {
        const updated = await submitNoticeReview(noticeId, decision);
        markNoticeRead(updated.id);
        setBundle((prev) =>
          prev
            ? {
                ...prev,
                notices: prev.notices.map((n) => (n.id === updated.id ? updated : n)),
                commissions: {
                  ...prev.commissions,
                  notices: prev.commissions.notices.map((n) =>
                    n.id === updated.id ? updated : n,
                  ),
                },
              }
            : prev,
        );
      } finally {
        setReviewingNoticeId(null);
      }
    },
    [markNoticeRead],
  );

  return (
    <div className="fp-app-root">
      <a className="fp-skip-link" href="#main-content">
        {t.skipToContent}
      </a>
      <HeaderBar
        lang={lang}
        onLangChange={setLang}
        t={t}
        unreadNoticesCount={unreadMessagesCount}
        onOpenNotices={() => handleTabChange("messages")}
      />

      <div className="fp-shell">
        <div className="fp-sheet">
          <div className="fp-sheet-inner">
            <NavBar
              activeTab={activeTab}
              unreadMessagesCount={unreadMessagesCount}
              onTabChange={handleTabChange}
              t={t}
              rightSlot={
                <GlobalSearch
                  items={searchItems}
                  onSelectResult={handleSelectSearchResult}
                  t={t}
                />
              }
            />

          <main id="main-content" tabIndex={-1}>
            {phase === "loading" && (
              <section className="fp-state-panel" role="status" aria-live="polite">
                <p className="fp-eyebrow fp-eyebrow--normal">{t.states.loadingEyebrow}</p>
                <h2>{t.states.loadingTitle}</h2>
                <p>{t.states.loadingBody}</p>
              </section>
            )}

            {phase === "error" && (
              <section className="fp-state-panel" role="alert">
                <p className="fp-eyebrow fp-eyebrow--fact">{t.states.errorEyebrow}</p>
                <h2>{t.states.errorTitle}</h2>
                <p>
                  {t.states.errorBody}
                  {errorDetail ? ` (${errorDetail})` : ""}
                </p>
                <button type="button" className="fp-btn fp-btn-primary" onClick={() => void fetchAll()}>
                  {t.states.retry}
                </button>
              </section>
            )}

            {phase === "ready" && bundle && activeTab === "cases" && !selectedProduct && !selectedCase && (
              <section className="fp-state-panel" role="status">
                <p className="fp-eyebrow fp-eyebrow--normal">{t.states.emptyEyebrow}</p>
                <h2>{t.states.emptyTitle}</h2>
                <p>{t.states.emptyBody}</p>
              </section>
            )}

            {phase === "ready" && bundle && activeTab === "cases" && selectedProduct && (
              <ProductCatalogView
                product={selectedProduct}
                meta={bundle.meta}
                linkedCases={cases.filter((c) => c.productId === selectedProduct.id)}
                loadingDetail={!bundle.productDetails[selectedProduct.id]}
                onSelectCase={handleSelectCase}
                onBackToCases={() => {
                  setSelectedProductId(null);
                  pushAppRoute("cases", selectedId, null);
                }}
                lang={lang}
                t={t}
              />
            )}

            {phase === "ready" && bundle && activeTab === "cases" && !selectedProduct && selectedCase && (
              <CaseDossier
                selectedCase={selectedCase}
                onDecision={(item, dec) => void handleDecision(item, dec)}
                submittingId={submittingId}
                feedbackMsg={feedbackById[selectedCase.id] ?? null}
                lang={lang}
                t={t}
              />
            )}

            {phase === "ready" && bundle && activeTab === "messages" && (
              <MessagesTab
                meta={bundle.meta}
                notices={bundle.notices}
                cases={cases}
                selectedSenderId={selectedSenderId}
                highlightedNoticeId={highlightedNoticeId}
                readNoticeIds={readNoticeIds}
                onSelectSender={handleSelectSender}
                onMarkRead={markNoticeRead}
                onRefresh={handleRefreshNotices}
                refreshing={refreshingNotices}
                onReviewNotice={handleNoticeReview}
                reviewingNoticeId={reviewingNoticeId}
                onJumpToCase={handleSelectCase}
                onJumpToTab={(tab) => handleTabChange(tab)}
                lang={lang}
                t={t}
              />
            )}

            {phase === "ready" && bundle && activeTab === "overview" && (
              <OverviewTab bundle={bundle} lang={lang} t={t} />
            )}

            {phase === "ready" && bundle && activeTab === "commissions" && (
              <CommissionsTab
                bundle={bundle}
                lang={lang}
                t={t}
                onReviewNotice={handleNoticeReview}
                reviewingNoticeId={reviewingNoticeId}
              />
            )}

            {phase === "ready" && bundle && activeTab === "stores" && (
              <StoresTab bundle={bundle} lang={lang} t={t} />
            )}

            {phase === "ready" && bundle && activeTab === "ai_quality" && (
              <AiQualityTab bundle={bundle} lang={lang} t={t} metricsState={metricsState} />
            )}

            {phase === "ready" && (activeTab !== "cases" || selectedCase != null) && (
              <footer className="fp-footer">
                <span className="fp-section-tag">{t.footer.sourceLabel}</span>
                <p className="fp-footer-note">{t.footer.demoNote}</p>
              </footer>
            )}
          </main>
        </div>
      </div>

      {phase === "ready" && bundle && activeTab === "cases" && !selectedProduct && selectedCase && (
        <CaseQueue
          cases={cases}
          selectedCaseId={selectedCase.id}
          filter={filter}
          onFilterChange={setFilter}
          onSelectCase={handleSelectCase}
          t={t}
        />
      )}
      <NoticeToast
        toast={activeToast}
        meta={bundle?.meta ?? null}
        lang={lang}
        t={t}
        onOpen={handleOpenToast}
        onDismiss={dismissNoticeToast}
      />
      </div>
    </div>
  );
}
export default App;
