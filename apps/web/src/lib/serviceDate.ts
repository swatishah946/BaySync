"use client";
/**
 * Selected workshop service date, shared by every manager/parts screen and kept in the URL (?date=YYYY-MM-DD)
 * so refreshes and links keep the same day. Viewing another day never changes time and never triggers monitors:
 * the server clock is the only clock.
 */
import { useEffect, useState } from "react";

type L = (d: string | null) => void;
const listeners = new Set<L>();
let current: string | null = null;

function fromUrl(): string | null {
  if (typeof window === "undefined") return null;
  const v = new URLSearchParams(window.location.search).get("date");
  return v && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : null;
}

export function getServiceDate(): string | null {
  if (current === null) current = fromUrl() ?? (typeof window !== "undefined" ? sessionStorage.getItem("tq:date") : null);
  return current;
}

export function setServiceDate(d: string | null, today?: string) {
  current = d && d !== today ? d : null;
  if (typeof window !== "undefined") {
    if (current) sessionStorage.setItem("tq:date", current); else sessionStorage.removeItem("tq:date");
    const u = new URL(window.location.href);
    u.searchParams.delete("plan");
    if (current) u.searchParams.set("date", current); else u.searchParams.delete("date");
    window.history.replaceState(null, "", u.toString());
  }
  listeners.forEach((l) => l(current));
}

export function useServiceDate(): string | null {
  const [d, setD] = useState<string | null>(null);
  useEffect(() => {
    setD(getServiceDate());
    const l: L = (x) => setD(x);
    listeners.add(l);
    return () => { listeners.delete(l); };
  }, []);
  return d;
}

/** Append ?date= (or &date=) when a non-today date is selected. */
export function withDate(path: string, d: string | null): string {
  if (!d) return path;
  return path + (path.includes("?") ? "&" : "?") + "date=" + d;
}

export function shiftDate(iso: string, days: number): string {
  const [y, m, dd] = iso.split("-").map(Number);
  const x = new Date(Date.UTC(y, m - 1, dd + days));
  return x.toISOString().slice(0, 10);
}

export function dateLabel(iso: string): string {
  const [y, m, dd] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, dd)).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
}
