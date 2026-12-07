"use client";
import { getApiBase, getToken } from "./api";

export type RtStatus = "live" | "reconnecting" | "offline";
export interface RtEvent { kind: "event"; seq: number; id: string; type: string; payload: Record<string, unknown>; replay?: boolean; schedule_version?: number | null }

type Listener = (e: RtEvent) => void;
type StatusListener = (s: RtStatus, lastSync: number | null) => void;

/**
 * Shared realtime client: one authenticated socket per tab, server-assigned audiences only.
 * - Reconnects with exponential backoff (0.5s → 8s) and resumes from the persisted cursor (replay).
 * - Deduplicates events by durable event id; replayed events never raise toasts.
 * - Consumers refetch authorized REST resources when relevant event types arrive.
 */
class RealtimeClient {
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private statusListeners = new Set<StatusListener>();
  private seen: string[] = [];
  private seenSet = new Set<string>();
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stopped = true;
  status: RtStatus = "offline";
  lastSync: number | null = null;

  get cursor(): number {
    return Number(sessionStorage.getItem("tq_cursor") || 0);
  }
  set cursor(v: number) {
    if (v > this.cursor) sessionStorage.setItem("tq_cursor", String(v));
  }

  start() {
    if (!this.stopped) return;
    this.stopped = false;
    void this.connect();
    window.addEventListener("online", this.onOnline);
  }
  stop() {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.ws?.close();
    this.ws = null;
    window.removeEventListener("online", this.onOnline);
    this.setStatus("offline");
  }
  private onOnline = () => {
    if (this.status !== "live") {
      this.attempt = 0;
      void this.connect();
    }
  };

  private setStatus(s: RtStatus) {
    this.status = s;
    this.statusListeners.forEach((l) => l(s, this.lastSync));
  }

  private async connect() {
    const token = getToken();
    if (!token || this.stopped) return;
    const base = await getApiBase();
    const origin = base || `${window.location.protocol}//${window.location.host}`;
    const url = `${origin.replace(/^http/, "ws")}/api/ws`;
    try {
      this.ws?.close();
    } catch {}
    const ws = new WebSocket(url);
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      // authenticate with the first message: tokens never appear in URLs or proxy logs
      ws.send(JSON.stringify({ type: "auth", token, cursor: this.cursor }));
    };
    ws.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      this.lastSync = Date.now();
      if (msg.kind === "hello") {
        this.setStatus("live");
        // a reconnect gap may have hidden updates: tell views to refetch their snapshot
        this.emit({ kind: "event", seq: msg.cursor, id: `resync-${Date.now()}`, type: "client.resync", payload: {}, replay: true });
        return;
      }
      if (msg.kind === "cursor" || msg.kind === "ping" || msg.kind === "pong") {
        if (typeof msg.seq === "number") this.cursor = msg.seq;
        if (this.status !== "live") this.setStatus("live");
        else this.statusListeners.forEach((l) => l("live", this.lastSync));
        return;
      }
      if (msg.kind === "event") {
        this.cursor = msg.seq;
        if (this.seenSet.has(msg.id)) return;
        this.seenSet.add(msg.id);
        this.seen.push(msg.id);
        if (this.seen.length > 2000) this.seenSet.delete(this.seen.shift()!);
        this.emit(msg as RtEvent);
      }
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (this.stopped) return;
      if (ev.code === 4401) {
        // session revoked or expired: send the user back to sign in
        this.setStatus("offline");
        window.dispatchEvent(new Event("tq:session-expired"));
        return;
      }
      this.setStatus(navigator.onLine ? "reconnecting" : "offline");
      const delay = Math.min(8000, 500 * 2 ** this.attempt++);
      this.timer = setTimeout(() => void this.connect(), delay);
    };
    ws.onerror = () => ws.close();
  }

  private emit(e: RtEvent) {
    this.listeners.forEach((l) => {
      try {
        l(e);
      } catch (err) {
        console.error(err);
      }
    });
  }

  on(l: Listener) {
    this.listeners.add(l);
    return () => { this.listeners.delete(l); };
  }
  onStatus(l: StatusListener) {
    this.statusListeners.add(l);
    l(this.status, this.lastSync);
    return () => { this.statusListeners.delete(l); };
  }
}

let client: RealtimeClient | null = null;
export function realtime(): RealtimeClient {
  if (!client) client = new RealtimeClient();
  return client;
}
