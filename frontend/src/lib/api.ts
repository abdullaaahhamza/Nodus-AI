// Thin fetch wrapper: bearer auth, one automatic refresh on 401, RFC 7807 error parsing.
// The access token lives in memory only. The rotating refresh token is kept in sessionStorage so a reload keeps the
// session but closing the tab ends it (an httpOnly-cookie mode is listed as future hardening in docs/09-security.md).

const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "/api/v1";
const REFRESH_KEY = "nodus.refresh";

let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;
let onSessionEnded: (() => void) | null = null;

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  expires_in: number;
}

export function setTokens(t: TokenPair | null) {
  accessToken = t?.access_token ?? null;
  if (t) sessionStorage.setItem(REFRESH_KEY, t.refresh_token);
  else sessionStorage.removeItem(REFRESH_KEY);
}

export function hasRefreshToken() {
  return sessionStorage.getItem(REFRESH_KEY) !== null;
}

export function onSessionEnd(fn: () => void) {
  onSessionEnded = fn;
}

export async function refreshSession(): Promise<boolean> {
  const rt = sessionStorage.getItem(REFRESH_KEY);
  if (!rt) return false;
  refreshing ??= (async () => {
    try {
      const r = await fetch(`${BASE}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: rt }),
      });
      if (!r.ok) {
        // Only a definite rejection ends the session. A 5xx (e.g. the API restarting during a deploy) keeps the
        // refresh token so the next attempt can succeed.
        if (r.status >= 400 && r.status < 500) setTokens(null);
        return false;
      }
      setTokens((await r.json()) as TokenPair);
      return true;
    } catch {
      return false; // network error: keep the refresh token
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

async function parseError(r: Response): Promise<ApiError> {
  try {
    const body = await r.json();
    const detail =
      typeof body.detail === "string"
        ? body.detail
        : Array.isArray(body.errors)
          ? body.errors.map((e: { msg?: string; message?: string }) => e.msg ?? e.message).join("; ")
          : (body.title ?? r.statusText);
    return new ApiError(r.status, detail, body.code);
  } catch {
    return new ApiError(r.status, r.statusText);
  }
}

type Opts = { method?: string; body?: unknown; headers?: Record<string, string>; form?: FormData };

export async function api<T>(path: string, opts: Opts = {}, retry = true): Promise<T> {
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const r = await fetch(`${BASE}${path}`, { method: opts.method ?? (body ? "POST" : "GET"), headers, body });
  if (r.status === 401 && retry && !path.startsWith("/auth/")) {
    if (await refreshSession()) return api<T>(path, opts, false);
    onSessionEnded?.();
  }
  if (!r.ok) throw await parseError(r);
  if (r.status === 204) return undefined as T;
  const type = r.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? r.json() : r.blob()) as Promise<T>;
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
