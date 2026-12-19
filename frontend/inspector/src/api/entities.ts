import type { DemoMeta } from "./types";

export const ENTITY_DISPLAY_NAMES: Record<string, string> = {
  s01: "Bozor24",
  s02: "SavdoNet",
  s03: "KatalogPlus",
  s04: "MahallaMarket",
  s05: "TexnoMir",
  s06: "ElektroSaroy",
  s07: "DigitalUy",
  s08: "MaishiyPlus",
  s09: "OziqPlus",
  s10: "YashilSavat",
  s11: "RizqMarket",
  s12: "ShahrimMarket",
  s13: "SogLomApteka",
  s14: "Shifo24",
  s15: "DoriMarkaz",
  demo_online: "Zarafshon Savdo",
  demo_market: "Sabo Market",
  demo_hyper: "Chorsu Giper",
  demo_bozor: "Anor Savdo",
  demo_express: "Toshkent Ekspress",
  demo_mini: "Mahalla Mini",
  demo_marketplace: "Bozor24",
  demo_mall: "Ipak Yo‘li Mall",
};

const SYNTHETIC_BRAND_SCENARIO_IDS = new Set(["demo_marketplace"]);

export function resolveEntityName(
  id: string | null | undefined,
  fallbackName?: string | null,
  meta?: DemoMeta | null,
): string {
  if (id) {
    const fromMeta =
      meta?.stores.find((s) => s.id === id)?.name ||
      meta?.marketplaces.find((m) => m.id === id)?.name;
    if (fromMeta && !fromMeta.startsWith("Demo ")) {
      return fromMeta;
    }
    if (ENTITY_DISPLAY_NAMES[id]) {
      return ENTITY_DISPLAY_NAMES[id];
    }
  }
  if (fallbackName && ENTITY_DISPLAY_NAMES[fallbackName]) {
    return ENTITY_DISPLAY_NAMES[fallbackName];
  }
  return fallbackName || id || "—";
}

export function isSyntheticBrandScenario(
  id: string | null | undefined,
  flagFromApi?: boolean,
): boolean {
  if (typeof flagFromApi === "boolean") return flagFromApi;
  return Boolean(id && SYNTHETIC_BRAND_SCENARIO_IDS.has(id));
}
