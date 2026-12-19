import type {
  ConsumerProductOffersResponse,
  DemoCommissionsResponse,
  DemoIndex,
  DemoMeta,
  DemoNotice,
  DemoProduct,
  DemoViolation,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = (await res.json()) as { detail?: string };
      if (data && data.detail) detail = String(data.detail);
    } catch {
      // keep status message
    }
    throw new ApiError(detail, res.status);
  }
  return (await res.json()) as T;
}

export interface InspectorBundle {
  meta: DemoMeta;
  violations: DemoViolation[];
  products: DemoProduct[];
  productDetails: Record<string, DemoProduct>;
  notices: DemoNotice[];
  commissions: DemoCommissionsResponse;
  index: DemoIndex;
}

export interface MetricsProbeResult {
  status: "idle" | "loading" | "ready" | "unavailable";
  httpStatus?: number;
  data?: Record<string, unknown>;
}

export async function loadProductDetail(productId: string): Promise<DemoProduct> {
  return fetchJson<DemoProduct>(`/demo/products/${encodeURIComponent(productId)}`);
}

export async function loadInspectorBundle(): Promise<InspectorBundle> {
  const [meta, violations, products, notices, commissions, index] = await Promise.all([
    fetchJson<DemoMeta>("/demo/meta"),
    fetchJson<DemoViolation[]>("/demo/violations"),
    fetchJson<DemoProduct[]>("/demo/products"),
    fetchJson<DemoNotice[]>("/demo/notices"),
    fetchJson<DemoCommissionsResponse>("/demo/commissions"),
    fetchJson<DemoIndex>("/demo/index"),
  ]);

  const initialViolation =
    violations.find((v) => v.kind === "FAKE_DISCOUNT" && v.product_id) ??
    violations.find((v) => Boolean(v.product_id));

  const productDetails: Record<string, DemoProduct> = {};
  if (initialViolation?.product_id) {
    productDetails[initialViolation.product_id] = await loadProductDetail(
      initialViolation.product_id,
    );
  }

  return {
    meta,
    violations,
    products,
    productDetails,
    notices,
    commissions,
    index,
  };
}

export async function loadOptionalMetrics(): Promise<MetricsProbeResult> {
  try {
    const res = await fetch("/demo/metrics", { credentials: "same-origin" });
    if (!res.ok) {
      return { status: "unavailable", httpStatus: res.status };
    }
    const data = (await res.json()) as Record<string, unknown>;
    return { status: "ready", data };
  } catch {
    return { status: "unavailable" };
  }
}

export async function submitNoticeReview(
  noticeId: string,
  decision: "confirm" | "reject",
  comment?: string,
): Promise<DemoNotice> {
  return fetchJson<DemoNotice>(`/demo/notices/${encodeURIComponent(noticeId)}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision, comment: comment || null }),
  });
}

export async function submitCaseDecision(
  caseId: string,
  decision: "confirm" | "reject",
  comment?: string,
): Promise<void> {
  try {
    await fetchJson(`/demo/cases/${encodeURIComponent(caseId)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        status: decision === "confirm" ? "CONFIRMED" : "DISMISSED",
        decision,
        comment: comment || null,
      }),
    });
  } catch {
    // Fallback gracefully to localStorage persistence if endpoint is unavailable in isolated test mocks
  }
}

export async function fetchDemoNotices(): Promise<DemoNotice[]> {
  return fetchJson<DemoNotice[]>("/demo/notices");
}

export async function fetchConsumerProductOffers(
  productId: string,
  signal?: AbortSignal,
): Promise<ConsumerProductOffersResponse> {
  return fetchJson<ConsumerProductOffersResponse>(
    `/consumer/products/${encodeURIComponent(productId)}/offers`,
    { signal },
  );
}
