// Thin typed fetch wrapper. No axios/react-query here — three endpoints
// with one shared concern (CSRF header + credentials) don't need a data
// library; they need this file read once.
import type {
  ApprovalDecision,
  CallDetail,
  CallSummary,
  LoginResponse,
  MeResponse,
  PendingApproval,
} from "../types";

// Runtime-configurable, not just a build-time env var (docs/adr/0019):
// the API is self-hosted behind a Cloudflare Tunnel whose URL changes on
// every restart, so a value baked in at `npm run build` would go stale
// the moment the tunnel restarts. localStorage is safe to use for this —
// it's a public URL, not a secret (contrast the CSRF token above, which
// deliberately never touches storage).
const API_BASE_URL_STORAGE_KEY = "dispatch.apiBaseUrl";

// cloudflared prints its quick-tunnel URL padded with spaces inside an
// ASCII box (`|  https://....trycloudflare.com  |`) — selecting the line
// to copy it very easily grabs that padding too, and a URL with trailing
// whitespace fails DNS resolution with no useful error in the browser.
// Trimmed on both read and write so a bad value already in storage from
// before this fix self-heals the next time this runs, not just new saves.
function normalizeApiBaseUrl(url: string): string {
  return url.trim().replace(/\/+$/, "");
}

export function getApiBaseUrl(): string {
  try {
    const stored = localStorage.getItem(API_BASE_URL_STORAGE_KEY);
    if (stored) return normalizeApiBaseUrl(stored);
  } catch {
    // localStorage can throw (private browsing, blocked site data) —
    // fall through to the build-time default below.
  }
  return normalizeApiBaseUrl(import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000");
}

export function setApiBaseUrl(url: string): void {
  try {
    localStorage.setItem(API_BASE_URL_STORAGE_KEY, normalizeApiBaseUrl(url));
  } catch {
    // Best effort, same reasoning as getApiBaseUrl above.
  }
}

// Held in memory only, deliberately — see security.py's module docstring
// on the backend. It never touches localStorage/sessionStorage: anything
// written there survives an XSS payload long enough to be exfiltrated,
// and this token is exactly what guards the approval-decision endpoint.
// A full page reload loses it; `restoreSession()` below gets it back from
// `GET /auth/me`, which costs one request, not a security problem.
let csrfToken: string | null = null;

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = "ApiError";
  }
}

async function request<T>(
  path: string,
  options: { method?: string; body?: unknown; needsCsrf?: boolean } = {},
): Promise<T> {
  const { method = "GET", body, needsCsrf = false } = options;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (needsCsrf) {
    if (csrfToken === null) {
      throw new ApiError(0, "No CSRF token — call restoreSession() or login() first.");
    }
    headers["X-CSRF-Token"] = csrfToken;
  }

  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    method,
    headers,
    // Required on every call, not just mutating ones: this is what makes
    // the browser send/receive the httpOnly session cookie cross-origin
    // (dashboard and API are different origins — docs/adr/0017).
    credentials: "include",
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  if (response.status === 204) {
    return undefined as T;
  }

  const payload = (await response.json().catch(() => null)) as
    | (T & { message?: string })
    | null;

  if (!response.ok) {
    throw new ApiError(response.status, payload?.message ?? `Request failed (${response.status})`);
  }

  return payload as T;
}

export async function login(email: string, password: string): Promise<LoginResponse> {
  const result = await request<LoginResponse>("/auth/login", {
    method: "POST",
    body: { email, password },
  });
  csrfToken = result.csrf_token;
  return result;
}

export async function logout(): Promise<void> {
  try {
    await request<void>("/auth/logout", { method: "POST", needsCsrf: true });
  } finally {
    csrfToken = null;
  }
}

/** Call once on app load: recovers `csrfToken` from the still-valid
 * cookie, or returns null if there's no session (never logged in, or it
 * expired/was never configured). See the module-level comment above.
 */
export async function restoreSession(): Promise<MeResponse | null> {
  try {
    const me = await request<MeResponse>("/auth/me");
    csrfToken = me.csrf_token;
    return me;
  } catch {
    csrfToken = null;
    return null;
  }
}

export function listApprovals(): Promise<PendingApproval[]> {
  return request<PendingApproval[]>("/approvals");
}

export function decideApproval(
  approvalId: string,
  decision: "approved" | "rejected",
): Promise<ApprovalDecision> {
  return request<ApprovalDecision>(`/approvals/${approvalId}/decide`, {
    method: "POST",
    body: { decision },
    needsCsrf: true,
  });
}

export function listCalls(): Promise<CallSummary[]> {
  return request<CallSummary[]>("/calls");
}

export function getCall(callId: string): Promise<CallDetail> {
  return request<CallDetail>(`/calls/${callId}`);
}
