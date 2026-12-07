"use client";

export type Role = "manager" | "technician" | "parts" | "customer";
export interface SessionUser { id: number; email: string; name: string; role: Role; dealership_id: number }

let apiBase: string | null = null;
let configPromise: Promise<string> | null = null;

/** API base URL is resolved at runtime (served by /runtime-config), so ports are configurable without rebuilds. */
export async function getApiBase(): Promise<string> {
  if (apiBase !== null) return apiBase;
  if (!configPromise) {
    configPromise = fetch("/runtime-config", { cache: "no-store" })
      .then((r) => r.json())
      .then((c: { apiUrl?: string }) => {
        const raw = (c.apiUrl || "").trim();
        // "/" (or "same-origin") = one public origin behind the gateway: the browser never calls its own localhost
        let url = raw === "/" || raw === "same-origin" ? "" : raw.replace(/\/$/, "");
        if (raw === "") url = `${window.location.protocol}//${window.location.hostname}:8000`;
        apiBase = url;
        return url;
      })
      .catch(() => {
        apiBase = `${window.location.protocol}//${window.location.hostname}:8000`;
        return apiBase;
      });
  }
  return configPromise;
}

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem("tq_token");
}
export function getUser(): SessionUser | null {
  if (typeof window === "undefined") return null;
  const raw = window.localStorage.getItem("tq_user");
  return raw ? (JSON.parse(raw) as SessionUser) : null;
}
export function setSession(token: string, user: SessionUser) {
  window.localStorage.setItem("tq_token", token);
  window.localStorage.setItem("tq_user", JSON.stringify(user));
}
export function clearSession() {
  window.localStorage.removeItem("tq_token");
  window.localStorage.removeItem("tq_user");
  window.sessionStorage.removeItem("tq_cursor");
}

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(errorText(detail));
    this.status = status;
    this.detail = detail;
  }
}

export function errorText(detail: unknown): string {
  if (!detail) return "Request failed";
  if (typeof detail === "string") return detail;
  if (typeof detail === "object") {
    const d = detail as Record<string, unknown>;
    if (Array.isArray(d.reasons)) return `${d.message ?? "Blocked"}: ${(d.reasons as string[]).join("; ")}`;
    if (Array.isArray(d.violations))
      return `${d.message ?? "Invalid"}: ${(d.violations as { message: string }[]).map((v) => v.message).join("; ")}`;
    if (d.message) return String(d.message);
  }
  return JSON.stringify(detail);
}

export async function api<T = unknown>(path: string, opts: { method?: string; body?: unknown; headers?: Record<string, string>; raw?: boolean } = {}): Promise<T> {
  const base = await getApiBase();
  const headers: Record<string, string> = { ...(opts.headers || {}) };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body: BodyInit | undefined;
  if (opts.body instanceof FormData) body = opts.body;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(`${base}/api${path}`, { method: opts.method || (body ? "POST" : "GET"), headers, body });
  if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/auth/login")) {
    clearSession();
    window.location.href = "/login?expired=1";
  }
  if (opts.raw) {
    if (!res.ok) throw new ApiError(res.status, await res.text());
    return res as unknown as T;
  }
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new ApiError(res.status, data?.detail ?? data);
  return data as T;
}

export async function download(path: string, filename: string) {
  const res = await api<Response>(path, { raw: true });
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export async function blobUrl(path: string): Promise<string> {
  const res = await api<Response>(path, { raw: true });
  return URL.createObjectURL(await res.blob());
}

export function newKey(prefix = "k") {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export const inr = (paise: number | null | undefined) =>
  paise == null ? "—" : `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/** Prices: a missing price is "Estimate pending" (never ₹0); an explicit zero is "No charge · ₹0". */
export const price = (paise: number | null | undefined, label?: string | null) =>
  label ? label : paise == null ? "Estimate pending" : inr(paise);

export function fmtMin(m: number | null | undefined): string {
  if (m == null) return "—";
  const h = Math.floor(m / 60) % 24, mm = m % 60;
  const suf = h < 12 ? "AM" : "PM";
  const h12 = h % 12 || 12;
  return `${String(h12).padStart(2, "0")}:${String(mm).padStart(2, "0")} ${suf}`;
}

export function homeFor(role: Role) {
  return { manager: "/manager", technician: "/tech", parts: "/parts", customer: "/customer" }[role];
}
