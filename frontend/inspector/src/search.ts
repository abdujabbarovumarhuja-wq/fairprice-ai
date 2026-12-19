import { toStandardUzbek } from '../../shared/uzbek';
import type { InspectorBundle } from "./api/client";
import { resolveEntityName } from "./api/entities";
import { pickLocalized, type InspectorCase, type LangCode } from "./api/types";
import type { NavTab, TranslationDict } from "./i18n/translations";
import { formatCurrency } from "./i18n/useI18n";

export interface SearchResult {
  id: string;
  kind: "case" | "product" | "notice" | "store" | "marketplace";
  badge: string;
  title: string;
  subtitle: string;
  routeTab: NavTab;
  routeParamId?: string | null;
  routeProductId?: string | null;
  highlightNoticeId?: string | null;
  idTerms: string;
  productTerms: string;
  storeTerms: string;
  metaTerms: string;
}

const APOSTROPHES = /['’‘`ʻʼʹ′\u02bb\u02bc]/g;

/** Normalize text across case, `ё -> е`, whitespace, and all Uzbek apostrophe variants. */
export function normalizeSearch(raw: string): string {
  return toStandardUzbek(raw)
    .toLowerCase()
    .replace(/ё/g, "е")
    .replace(APOSTROPHES, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function stripApostrophes(normalized: string): string {
  return normalized.replace(/'/g, "");
}

const QUERY_ALIASES: [RegExp, string[]][] = [
  [/бозор/g, ["bozor24", "demo_marketplace", "s01"]],
  [/савдо/g, ["savdonet", "s02"]],
  [/каталог/g, ["katalogplus", "s03"]],
  [/техно/g, ["texnomir", "s05"]],
  [/электро/g, ["elektrosaroy", "s06"]],
  [/озиқ|озик/g, ["oziqplus", "s09"]],
  [/яшил/g, ["yashilsavat", "s10"]],
  [/ризқ|ризк/g, ["rizqmarket", "s11"]],
  [/шахрим|шаҳрим/g, ["shahrimmarket", "s12"]],
  [/соғлом|соглом/g, ["soglomapteka", "s13"]],
  [/шифо/g, ["shifo24", "s14"]],
  [/дори/g, ["dorimarkaz", "s15"]],
  [/анор/g, ["anor savdo", "demo_bozor"]],
  [/сабо/g, ["sabo market", "demo_market"]],
  [/зарафшон/g, ["zarafshon savdo", "demo_online"]],
  [/чорсу/g, ["chorsu giper", "demo_hyper"]],
  [/тошкент|ташкент/g, ["toshkent ekspress", "demo_express"]],
  [/махалл|маҳалл/g, ["mahalla mini", "mahallamarket", "demo_mini", "s04"]],
  [/ипак/g, ["ipak yo'li mall", "demo_mall"]],
  [/масл|oil|sunflower|olive/g, ["yog", "kungaboqar", "zaytun", "масло", "oil"]],
  [/shaka|сахар|sugar/g, ["shakar", "сахар", "sugar"]],
  [/tuxum|яиц|яйц|eggs?/g, ["tuxum", "яйца", "eggs"]],
  [/мук|flour/g, ["un", "мука", "flour"]],
  [/молок|milk/g, ["sut", "молоко", "milk"]],
  [/чай|tea/g, ["choy", "чай", "tea"]],
  [/рис|rice/g, ["guruch", "рис", "rice"]],
  [/творог|cottage/g, ["tvorog", "творог", "cottage"]],
  [/сметан|sour cream/g, ["smetana", "сметана", "sour cream"]],
  [/сыр|cheese/g, ["pishloq", "сыр", "cheese"]],
  [/шокол|chocol/g, ["shokolad", "шоколад", "chocolate"]],
  [/хлеб|bread/g, ["non", "хлеб", "bread"]],
  [/карто|potato/g, ["kartoshka", "картофель", "potato"]],
  [/мед|honey/g, ["asal", "мед", "honey"]],
  [/комисс/g, ["komissiya", "commission"]],
  [/commission/g, ["komissiya", "комиссия"]],
  [/фейк|fake/g, ["soxta", "fake_discount", "поддельн", "фейк"]],
  [/скидк|discount/g, ["chegirma", "fake_discount", "скидк"]],
  [/уведомл|сообщен/g, ["xabarnoma", "notice"]],
  [/notice|message/g, ["xabarnoma", "уведомление"]],
  [/рассроч|installment|muddatli/g, ["installment_markup", "muddatli", "рассроч"]],
  [/дефицит|scarcity|tanqislik/g, ["fake_scarcity", "qoldiq", "остаток"]],
];

export function buildSearchIndex(
  bundle: InspectorBundle,
  cases: InspectorCase[],
  t: TranslationDict,
  lang: LangCode = "uz",
): SearchResult[] {
  const results: SearchResult[] = [];
  const productById = new Map(bundle.products.map((p) => [p.id, p]));
  const casesByProduct = new Map<string, InspectorCase[]>();

  for (const c of cases) {
    if (c.productId) {
      const list = casesByProduct.get(c.productId) ?? [];
      list.push(c);
      casesByProduct.set(c.productId, list);
    }
    const prod = c.productId ? productById.get(c.productId) : undefined;
    const kindMeta = t.caseKinds[c.kind] ?? { title: c.kind };
    const statusLabel =
      c.severity === "INSUFFICIENT_DATA"
        ? t.queue.insufficient
        : t.statuses[c.severity] || c.severity;

    const idTerms = [c.id, c.productId ?? "", c.storeId].filter(Boolean).join(" ");
    const productTerms = c.productId
      ? [
          c.productName,
          c.productNameI18n?.uz,
          c.productNameI18n?.ru,
          c.productNameI18n?.en,
          prod?.name,
          prod?.name_i18n?.uz,
          prod?.name_i18n?.ru,
          prod?.name_i18n?.en,
          c.pack,
          c.packI18n?.uz,
          c.packI18n?.ru,
          c.packI18n?.en,
          prod?.brand,
          c.brand,
        ]
          .filter(Boolean)
          .join(" ")
      : "";
    const storeTerms = [c.storeId, c.storeName].filter(Boolean).join(" ");
    const metaTerms = [c.kind, c.severity, statusLabel, kindMeta.title].filter(Boolean).join(" ");

    results.push({
      id: `case:${c.id}`,
      kind: "case",
      badge: `${t.search.typeCase} · ${c.id}`,
      title: `${kindMeta.title} — ${c.storeName}`,
      subtitle: [c.productName, c.pack, statusLabel].filter(Boolean).join(" · "),
      routeTab: "cases",
      routeParamId: c.id,
      idTerms,
      productTerms,
      storeTerms,
      metaTerms,
    });
  }

  for (const p of bundle.products) {
    const locName = pickLocalized(p.name_i18n, p.name, lang);
    const locPack = pickLocalized(p.pack_i18n, p.pack, lang);
    const linked = casesByProduct.get(p.id) ?? [];
    const minPrice =
      p.offers.length > 0 ? Math.min(...p.offers.map((o) => o.price)) : null;

    const subtitleParts =
      linked.length > 0
        ? [
            `${linked.length} ${t.queue.countLabel}`,
            `${p.offers.length} ${t.catalog.offersCountLabel}`,
          ]
        : [
            t.search.noCasesMeta,
            `${p.offers.length} ${t.catalog.offersCountLabel}`,
            minPrice != null ? `${t.catalog.fromPrice} ${formatCurrency(minPrice, lang)}` : "",
          ];

    const productTerms = [
      locName,
      p.name,
      p.name_i18n?.uz,
      p.name_i18n?.ru,
      p.name_i18n?.en,
      locPack,
      p.pack,
      p.pack_i18n?.uz,
      p.pack_i18n?.ru,
      p.pack_i18n?.en,
      p.brand,
    ]
      .filter(Boolean)
      .join(" ");

    results.push({
      id: `product:${p.id}`,
      kind: "product",
      badge: `${t.search.typeProduct} · ${p.id}`,
      title: locPack ? `${locName} · ${locPack}` : locName,
      subtitle: subtitleParts.filter(Boolean).join(" · "),
      routeTab: "cases",
      routeProductId: p.id,
      idTerms: p.id,
      productTerms,
      storeTerms: "",
      metaTerms: "",
    });
  }

  for (const n of bundle.notices) {
    const senderName = resolveEntityName(n.store_id, n.store_name, bundle.meta);
    const kindText =
      n.kind === "COMMISSION" ? t.messages.noticeKindCommission : t.messages.noticeKindPrice;
    const prod = n.product_id ? productById.get(n.product_id) : undefined;
    const locProductName = n.product_id
      ? pickLocalized(n.product_name_i18n ?? prod?.name_i18n, n.product_name ?? prod?.name, lang)
      : "";
    const locCategory = pickLocalized(n.category_i18n, n.category || kindText, lang);
    const statusText = t.noticeStatuses[n.status] || n.status;

    const idTerms = [n.id, n.product_id ?? "", n.store_id].filter(Boolean).join(" ");
    const productTerms = n.product_id
      ? [
          locProductName,
          n.product_name,
          n.product_name_i18n?.uz,
          n.product_name_i18n?.ru,
          n.product_name_i18n?.en,
          prod?.name,
          prod?.name_i18n?.uz,
          prod?.name_i18n?.ru,
          prod?.name_i18n?.en,
          prod?.brand,
        ]
          .filter(Boolean)
          .join(" ")
      : "";
    const storeTerms = [n.store_id, senderName].filter(Boolean).join(" ");
    const metaTerms = [
      n.kind,
      kindText,
      statusText,
      n.status,
      !n.product_id ? locCategory : "",
    ]
      .filter(Boolean)
      .join(" ");

    results.push({
      id: `notice:${n.id}`,
      kind: "notice",
      badge: `${t.search.typeNotice} · ${n.id}`,
      title: `${senderName} — ${locProductName || kindText}`,
      subtitle: [locCategory, `${n.old} → ${n.new} ${n.unit}`, statusText]
        .filter(Boolean)
        .join(" · "),
      routeTab: "messages",
      routeParamId: n.store_id,
      highlightNoticeId: n.id,
      idTerms,
      productTerms,
      storeTerms,
      metaTerms,
    });
  }

  for (const s of bundle.meta.stores) {
    const name = resolveEntityName(s.id, s.name, bundle.meta);
    results.push({
      id: `store:${s.id}`,
      kind: "store",
      badge: t.search.typeStore,
      title: name,
      subtitle: s.id,
      routeTab: "stores",
      routeParamId: null,
      idTerms: s.id,
      productTerms: "",
      storeTerms: `${s.id} ${s.name} ${name}`,
      metaTerms: t.search.typeStore,
    });
  }

  for (const m of bundle.meta.marketplaces) {
    const name = resolveEntityName(m.id, m.name, bundle.meta);
    results.push({
      id: `mp:${m.id}`,
      kind: "marketplace",
      badge: t.search.typeMarketplace,
      title: name,
      subtitle: m.id,
      routeTab: "commissions",
      routeParamId: null,
      idTerms: m.id,
      productTerms: "",
      storeTerms: `${m.id} ${m.name} ${name}`,
      metaTerms: t.search.typeMarketplace,
    });
  }

  return results;
}

export function searchWorkspace(
  items: SearchResult[],
  rawQuery: string,
  limit = 10,
): SearchResult[] {
  const qNorm = normalizeSearch(rawQuery);
  if (!qNorm) return [];
  const qBare = stripApostrophes(qNorm);

  const candidates = [qBare];
  for (const [pattern, expansions] of QUERY_ALIASES) {
    pattern.lastIndex = 0;
    if (pattern.test(qNorm) || pattern.test(qBare)) {
      for (const exp of expansions) {
        candidates.push(stripApostrophes(normalizeSearch(exp)));
      }
    }
  }

  const uniqueTerms = Array.from(new Set(candidates.filter(Boolean)));
  const scored: { item: SearchResult; score: number }[] = [];

  for (const item of items) {
    const idNorm = normalizeSearch(item.idTerms);
    const idTokens = idNorm.split(" ").filter(Boolean);
    const prodBare = stripApostrophes(normalizeSearch(item.productTerms));
    const storeBare = stripApostrophes(normalizeSearch(item.storeTerms));
    const metaBare = stripApostrophes(normalizeSearch(item.metaTerms));
    const titleBare = stripApostrophes(normalizeSearch(item.title));

    let bestScore = 0;
    for (let i = 0; i < uniqueTerms.length; i += 1) {
      const term = uniqueTerms[i];
      const isDirect = i === 0;
      let score = 0;

      if (idTokens.some((tok) => tok === term || tok.startsWith(term))) {
        const exact = idTokens.some((tok) => tok === term);
        score = Math.max(score, exact ? 120 : 80);
      }
      if (prodBare && prodBare.includes(term)) {
        const startsWord = prodBare.startsWith(term) || prodBare.includes(` ${term}`);
        let base = (isDirect ? 55 : 38) + (startsWord ? 12 : 0) + (titleBare.includes(term) ? 6 : 0);
        if (item.kind === "case") base += 16;
        else if (item.kind === "product") base += 6;
        score = Math.max(score, base);
      }
      if (storeBare && storeBare.includes(term)) {
        let base = isDirect ? 48 : 32;
        if (item.kind === "store" || item.kind === "marketplace") base += 10;
        score = Math.max(score, base);
      }
      if (metaBare && metaBare.includes(term)) {
        score = Math.max(score, isDirect ? 22 : 14);
      }

      if (score > bestScore) {
        bestScore = score;
      }
    }

    if (bestScore > 0) {
      scored.push({ item, score: bestScore });
    }
  }

  scored.sort((a, b) => b.score - a.score || a.item.title.localeCompare(b.item.title));
  return scored.slice(0, limit).map((entry) => entry.item);
}
