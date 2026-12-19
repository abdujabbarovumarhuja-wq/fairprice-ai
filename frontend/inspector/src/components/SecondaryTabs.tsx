import SellerStores from "./SellerStores";
import type { InspectorBundle, MetricsProbeResult } from "../api/client";
import { isSyntheticBrandScenario, resolveEntityName } from "../api/entities";
import type { DemoNotice } from "../api/types";
import { type Lang, type TranslationDict } from "../i18n/translations";
import { formatPercent, formatShortDate } from "../i18n/useI18n";

interface TabProps {
  bundle: InspectorBundle;
  lang: Lang;
  t: TranslationDict;
}

interface CommissionsTabProps extends TabProps {
  onReviewNotice: (noticeId: string, decision: "confirm" | "reject") => Promise<void>;
  reviewingNoticeId: string | null;
}

interface AiQualityTabProps extends TabProps {
  metricsState: MetricsProbeResult;
}

export function OverviewTab({ bundle, t }: TabProps) {
  const { index, violations, notices, meta } = bundle;
  const storesCount = new Set([
    ...meta.stores.map((s) => s.id),
    ...meta.marketplaces.map((m) => m.id),
  ]).size;
  const formulaText = index.formula;

  return (
    <section className="fp-tab-section fp-panel-reveal" aria-labelledby="fp-overview-title">
      <p className="fp-eyebrow fp-eyebrow--normal">{t.overview.eyebrow}</p>
      <h1 id="fp-overview-title" className="fp-case-title">
        {t.overview.title}
      </h1>
      <p className="fp-case-subtitle">{t.overview.subtitle}</p>

      <div className="fp-kpi-strip">
        <div className="fp-kpi-cell">
          <p className="fp-section-tag">{t.overview.kpiIndex}</p>
          <p className="fp-kpi-value">{index.score}%</p>
          <p className="fp-footer-note">
            {index.clean_offers} / {index.offers}
          </p>
        </div>
        <div className="fp-kpi-cell">
          <p className="fp-section-tag">{t.overview.kpiClean}</p>
          <p className="fp-kpi-value">{index.clean_offers}</p>
        </div>
        <div className="fp-kpi-cell">
          <p className="fp-section-tag">{t.overview.kpiViolations}</p>
          <p className="fp-kpi-value">{violations.length}</p>
        </div>
        <div className="fp-kpi-cell">
          <p className="fp-section-tag">{t.overview.kpiNotices}</p>
          <p className="fp-kpi-value">{notices.length}</p>
          <p className="fp-footer-note">{storesCount} stores</p>
        </div>
      </div>

      <p className="fp-footer-note">
        <strong>{t.overview.formulaNote}:</strong> {formulaText}
      </p>

      <div style={{ marginTop: "14px", display: "flex", gap: "10px", flexWrap: "wrap" }}>
        <a
          className="fp-btn fp-btn-secondary"
          href="/demo/reports/weekly.xlsx"
          download="fairprice_weekly_report.xlsx"
        >
          Excel hisobot (.xlsx) ↗
        </a>
      </div>
    </section>
  );
}

export function CommissionsTab({
  bundle,
  lang,
  t,
  onReviewNotice,
  reviewingNoticeId,
}: CommissionsTabProps) {
  const { commissions, meta } = bundle;
  const mpNames = new Map(
    commissions.marketplaces.map((m) => [m.id, resolveEntityName(m.id, m.name, meta)]),
  );

  const historyRows = Object.entries(commissions.history).flatMap(([id, pts]) =>
    pts.map((pt) => ({
      id,
      name: mpNames.get(id) || id,
      at: pt.at,
      rate: pt.rate,
    })),
  );

  const canReview = (n: DemoNotice) => n.status === "PENDING" || n.status === "SUSPICIOUS";

  return (
    <section className="fp-tab-section fp-panel-reveal" aria-labelledby="fp-comm-title">
      <p className="fp-eyebrow fp-eyebrow--normal">{t.commissions.eyebrow}</p>
      <h1 id="fp-comm-title" className="fp-case-title">
        {t.commissions.title}
      </h1>
      <p className="fp-case-subtitle">{t.commissions.subtitle}</p>

      <h2 className="fp-evidence-heading">{t.commissions.historyHeading}</h2>
      {historyRows.length === 0 ? (
        <p className="fp-footer-note">{t.commissions.noData}</p>
      ) : (
        <div className="fp-table-wrap">
          <table className="fp-table">
            <thead>
              <tr>
                <th>{t.commissions.marketplaceCol}</th>
                <th>{t.commissions.dateCol}</th>
                <th className="num">{t.commissions.rateCol}</th>
              </tr>
            </thead>
            <tbody>
              {historyRows.map((row) => (
                <tr key={`${row.id}-${row.at}`}>
                  <td>{row.name}</td>
                  <td>{formatShortDate(row.at, lang)}</td>
                  <td className="num">{formatPercent(row.rate, lang, false)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2 className="fp-evidence-heading" style={{ marginTop: "32px" }}>
        {t.commissions.noticesHeading}
      </h2>
      <div className="fp-table-wrap">
        <table className="fp-table">
          <thead>
            <tr>
              <th>{t.commissions.marketplaceCol}</th>
              <th>{t.commissions.dateCol}</th>
              <th className="num">{t.commissions.rateCol}</th>
              <th>{t.commissions.statusCol}</th>
              <th>{t.commissions.actionCol}</th>
            </tr>
          </thead>
          <tbody>
            {commissions.notices.map((n) => (
              <tr key={n.id}>
                <td>
                  {resolveEntityName(n.store_id, n.store_name, meta)}
                  {isSyntheticBrandScenario(n.store_id, n.synthetic_scenario) && (
                    <span className="fp-synthetic-tag" style={{ display: "block" }}>
                      {t.messages.syntheticBrandBadge}
                    </span>
                  )}
                </td>
                <td>{formatShortDate(n.effective_at, lang)}</td>
                <td className="num">
                  {n.old}% → {n.new}%
                </td>
                <td>
                  <span className={`fp-notice-status fp-notice-status--${n.status.toLowerCase()}`}>
                    {t.noticeStatuses[n.status] || n.status}
                  </span>
                </td>
                <td>
                  {canReview(n) ? (
                    <div style={{ display: "inline-flex", gap: "6px" }}>
                      <button
                        type="button"
                        className="fp-filter-btn"
                        disabled={reviewingNoticeId === n.id}
                        onClick={() => void onReviewNotice(n.id, "confirm")}
                      >
                        {t.actions.confirm}
                      </button>
                      <button
                        type="button"
                        className="fp-filter-btn"
                        disabled={reviewingNoticeId === n.id}
                        onClick={() => void onReviewNotice(n.id, "reject")}
                      >
                        {t.actions.reject}
                      </button>
                    </div>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function StoresTab(props: TabProps) {
  return <SellerStores {...props} />;
}

export function AiQualityTab({ metricsState, t }: AiQualityTabProps) {
  const m = metricsState.data;
  type Row = { kind: string; expected: number; found: number; precision: number | null; recall: number | null };
  type Match = { method: string; precision: number | null; recall: number | null; f1: number | null; coverage: number | null };
  const byKind = ((m?.by_kind as Row[] | undefined) ?? []);
  const matching = ((m?.matching as Match[] | undefined) ?? []);
  type Sens = { threshold: string; current: number; points: { value: number; current: boolean; precision: number; recall: number }[] };
  type Evaluation = { robustness: { seeds: number[]; micro: { tp: number; fp: number; fn: number; precision: number; recall: number } };
    sensitivity: Sens[]; grounding: { total: number; gemini: number } };
  const evaluation = (m?.evaluation as Evaluation | null | undefined) ?? null;
  const pct = (v: unknown) => (typeof v === "number" ? `${Math.round(v * 1000) / 10}%` : "—");
  const hasRealMetrics =
    metricsState.status === "ready" &&
    m != null &&
    typeof m.labeled === "number" &&
    (m.labeled as number) > 0;

  return (
    <section className="fp-tab-section fp-panel-reveal" aria-labelledby="fp-ai-title">
      <p className="fp-eyebrow fp-eyebrow--normal">{t.aiQuality.eyebrow}</p>
      <h1 id="fp-ai-title" className="fp-case-title">
        {t.aiQuality.title}
      </h1>
      <p className="fp-case-subtitle">{t.aiQuality.subtitle}</p>

      {metricsState.status === "loading" ? (
        <div className="fp-state-panel" role="status">
          <h2>{t.states.loadingTitle}</h2>
          <p>{t.states.loadingBody}</p>
        </div>
      ) : hasRealMetrics && m ? (
        <>
          <div className="fp-kpi-strip">
            <div className="fp-kpi-cell">
              <p className="fp-section-tag">{t.aiQuality.labeledLabel}</p>
              <p className="fp-kpi-value">{String(m.labeled)}</p>
            </div>
            <div className="fp-kpi-cell">
              <p className="fp-section-tag">{t.aiQuality.precisionLabel}</p>
              <p className="fp-kpi-value">{pct(m.precision)}</p>
            </div>
            <div className="fp-kpi-cell">
              <p className="fp-section-tag">{t.aiQuality.recallLabel}</p>
              <p className="fp-kpi-value">{pct(m.recall)}</p>
            </div>
            <div className="fp-kpi-cell">
              <p className="fp-section-tag">{t.aiQuality.f15Label}</p>
              <p className="fp-kpi-value">{pct(m.f1_5)}</p>
            </div>
          </div>
          {m.synthetic ? <p className="fp-footer-note">{t.aiQuality.syntheticNote}</p> : null}

          {byKind.length > 0 ? (
            <div className="fp-table-wrap" style={{ marginTop: "24px" }}>
              <table className="fp-table">
                <caption className="fp-section-tag" style={{ textAlign: "left" }}>
                  {t.aiQuality.byKindTitle}
                </caption>
                <thead>
                  <tr>
                    <th>{t.aiQuality.kindCol}</th>
                    <th>{t.aiQuality.expectedCol}</th>
                    <th>{t.aiQuality.foundCol}</th>
                    <th>{t.aiQuality.precisionLabel}</th>
                    <th>{t.aiQuality.recallLabel}</th>
                  </tr>
                </thead>
                <tbody>
                  {byKind.map((k) => (
                    <tr key={k.kind}>
                      <td>{k.kind}</td>
                      <td>{k.expected}</td>
                      <td>{k.found}</td>
                      <td>{pct(k.precision)}</td>
                      <td>{pct(k.recall)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          {evaluation ? (
            <>
              <h2 className="fp-section-tag" style={{ marginTop: "32px" }}>{t.aiQuality.robustTitle}</h2>
              <div className="fp-kpi-strip">
                <div className="fp-kpi-cell"><p className="fp-section-tag">{t.aiQuality.precisionLabel}</p><p className="fp-kpi-value">{pct(evaluation.robustness.micro.precision)}</p></div>
                <div className="fp-kpi-cell"><p className="fp-section-tag">{t.aiQuality.recallLabel}</p><p className="fp-kpi-value">{pct(evaluation.robustness.micro.recall)}</p></div>
              </div>
              <p className="fp-footer-note">{t.aiQuality.robustNote.replace("{tp}", String(evaluation.robustness.micro.tp)).replace("{fp}", String(evaluation.robustness.micro.fp)).replace("{fn}", String(evaluation.robustness.micro.fn))}</p>
              <div className="fp-table-wrap" style={{ marginTop: "24px" }}>
                <table className="fp-table">
                  <caption className="fp-section-tag" style={{ textAlign: "left" }}>{t.aiQuality.sensTitle}</caption>
                  <thead><tr><th>{t.aiQuality.thresholdCol}</th><th>{t.aiQuality.valueCol}</th><th>{t.aiQuality.precisionLabel}</th><th>{t.aiQuality.recallLabel}</th></tr></thead>
                  <tbody>
                    {evaluation.sensitivity.flatMap((s) => s.points.map((pt) => (
                      <tr key={`${s.threshold}-${pt.value}`}>
                        <td>{s.threshold}</td>
                        <td>{pt.value}{pt.current ? ` · ${t.aiQuality.currentLabel}` : ""}</td>
                        <td>{pct(pt.precision)}</td>
                        <td>{pct(pt.recall)}</td>
                      </tr>
                    )))}
                  </tbody>
                </table>
              </div>
              <p className="fp-footer-note">{t.aiQuality.groundingNote.replace("{g}", String(evaluation.grounding.gemini)).replace("{t}", String(evaluation.grounding.total))}</p>
            </>
          ) : null}

          {matching.length > 0 ? (
            <div className="fp-table-wrap" style={{ marginTop: "24px" }}>
              <table className="fp-table">
                <caption className="fp-section-tag" style={{ textAlign: "left" }}>
                  {t.aiQuality.matchingTitle}
                </caption>
                <thead>
                  <tr>
                    <th>{t.aiQuality.methodCol}</th>
                    <th>{t.aiQuality.precisionLabel}</th>
                    <th>{t.aiQuality.recallLabel}</th>
                    <th>{t.aiQuality.f1Label}</th>
                    <th>{t.aiQuality.coverageCol}</th>
                  </tr>
                </thead>
                <tbody>
                  {matching.map((x) => (
                    <tr key={x.method}>
                      <td>{x.method}</td>
                      <td>{pct(x.precision)}</td>
                      <td>{pct(x.recall)}</td>
                      <td>{pct(x.f1)}</td>
                      <td>{pct(x.coverage)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </>
      ) : (
        <div className="fp-state-panel" role="status">
          <h2>{t.aiQuality.unavailableTitle}</h2>
          <p>
            {t.aiQuality.unavailableBody}
            {metricsState.httpStatus ? ` (GET /demo/metrics → HTTP ${metricsState.httpStatus})` : ""}
          </p>
        </div>
      )}
    </section>
  );
}
