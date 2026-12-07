"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { realtime, RtEvent, RtStatus } from "./realtime";

/**
 * Fetch an authorized REST resource and refetch it when realtime events with matching type prefixes arrive.
 * topics: list of event-type prefixes (e.g. ["schedule.", "part."]); "*" = any event.
 */
export function useApi<T>(path: string | null, topics: string[] = ["*"]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(!!path);
  const pathRef = useRef(path);
  pathRef.current = path;
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const topicKey = topics.join("|");

  const load = useCallback(async () => {
    const p = pathRef.current;
    if (!p) return;
    try {
      const d = await api<T>(p);
      if (pathRef.current === p) {
        setData(d);
        setError(null);
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not load data");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    setLoading(!!path);
    if (path) void load();
  }, [path, load]);

  useEffect(() => {
    const tps = topicKey.split("|");
    return realtime().on((e: RtEvent) => {
      if (tps.includes("*") || e.type === "client.resync" || e.type === "clock.changed" ||
          tps.some((t) => e.type.startsWith(t))) {
        if (timer.current) clearTimeout(timer.current);
        timer.current = setTimeout(() => void load(), 250);
      }
    });
  }, [topicKey, load]);

  return { data, error, loading, reload: load, setData };
}

export function useRealtimeStatus() {
  const [s, setS] = useState<{ status: RtStatus; lastSync: number | null }>({ status: "offline", lastSync: null });
  useEffect(() => realtime().onStatus((status, lastSync) => setS({ status, lastSync })), []);
  return s;
}

export function useInterval(fn: () => void, ms: number) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    const id = setInterval(() => ref.current(), ms);
    return () => clearInterval(id);
  }, [ms]);
}

/** Wrap an async action with busy state + error/success reporting through the toast system. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const run = useCallback(async <R,>(fn: () => Promise<R>, ok?: string): Promise<R | undefined> => {
    setBusy(true);
    try {
      const r = await fn();
      if (ok) toast(ok, "success");
      return r;
    } catch (e) {
      toast(e instanceof Error ? e.message : "Action failed", "error");
      return undefined;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, run };
}

type ToastKind = "success" | "error" | "info" | "warning";
export interface Toast { id: number; text: string; kind: ToastKind }
const toastListeners = new Set<(t: Toast) => void>();
let toastId = 0;
export function toast(text: string, kind: ToastKind = "info") {
  const t = { id: ++toastId, text, kind };
  toastListeners.forEach((l) => l(t));
}
export function onToast(l: (t: Toast) => void) {
  toastListeners.add(l);
  return () => {
    toastListeners.delete(l);
  };
}
