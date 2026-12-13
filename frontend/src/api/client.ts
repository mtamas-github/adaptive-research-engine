import type { components } from "./schema";

/** Types generated from the API's OpenAPI contract (`npm run gen:api`). */
export type Schemas = components["schemas"];
export type ProjectSummary = Schemas["ProjectSummary"];
export type ProjectMetrics = Schemas["ProjectMetrics"];
export type Overview = Schemas["Overview"];
export type InvestigationSummary = Schemas["InvestigationSummary"];
export type InvestigationDetail = Schemas["InvestigationDetail"];
export type RunSummary = Schemas["RunSummary"];
export type RunDetail = Schemas["RunDetail"];
export type JobOut = Schemas["JobOut"];
export type Finding = Schemas["Finding"];
export type Findings = Schemas["Findings"];
export type EvidenceDetail = Schemas["EvidenceDetail"];
export type Sources = Schemas["Sources"];
export type GapWithInvestigation = Schemas["GapWithInvestigation"];
export type Conflicts = Schemas["Conflicts"];
export type DocumentOut = Schemas["DocumentOut"];
export type DocumentText = Schemas["DocumentText"];
export type Resources = Schemas["Resources"];
export type Reviews = Schemas["Reviews"];
export type ReviewItem = Schemas["ReviewItem"];
export type PlanSummary = Schemas["PlanSummary"];
export type PlanDetail = Schemas["PlanDetail"];
export type ItemState = Schemas["ItemState"];
export type Issue = Schemas["Issue"];
export type Consolidation = Schemas["Consolidation"];
export type ModelProfile = Schemas["ModelProfileOut"];
export type ProjectConfiguration = Schemas["Configuration"];
export type System = Schemas["System"];
export type Authority = Schemas["Authority"];
export type Criterion = Schemas["Criterion"];
export type Gap = Schemas["Gap"];
export type Dispatch = Schemas["Dispatch"];
// Amounts are strings in responses; requests accept the same shapes.
export type PlanContent = Schemas["PlanContent-Output"];
export type PlanItem = Schemas["PlanItem-Output"];
export type PlanLimits = Schemas["PlanLimits-Output"];
export type Workspace = Schemas["Workspace-Output"];

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const TOKEN = "are-api-token";

function token(): string | null {
  return window.sessionStorage.getItem(TOKEN);
}

export function setToken(value: string) {
  window.sessionStorage.setItem(TOKEN, value);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const t = token();
  if (t) headers.Authorization = `Bearer ${t}`;
  const response = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const data = await response.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* not JSON */
    }
    throw new ApiError(response.status, detail || `Request failed (${response.status})`);
  }
  return (await response.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body: unknown = {}) => request<T>("POST", path, body),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
};

/** Downloads through fetch so the optional bearer token is sent. */
export async function downloadFile(path: string, name: string): Promise<void> {
  const t = token();
  const response = await fetch(`/api${path}`, { headers: t ? { Authorization: `Bearer ${t}` } : {} });
  if (!response.ok) throw new ApiError(response.status, `Download failed (${response.status})`);
  const url = URL.createObjectURL(await response.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}
