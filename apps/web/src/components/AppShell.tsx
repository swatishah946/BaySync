"use client";
import {
  Contact,
  Bell, Boxes, CalendarClock, ChevronLeft, ChevronRight, ClipboardList, Gauge, Home, LayoutDashboard,
  LogOut, MessageSquare, Package, Receipt, ShieldAlert, Timer, UserRound, Users, Wrench, Car, CheckSquare,
  Clock3, Wallet, KeyRound,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import React, { useEffect, useMemo, useState } from "react";
import { api, clearSession, getUser, homeFor, Role, SessionUser } from "@/lib/api";
import { toast, useApi, useRealtimeStatus } from "@/lib/hooks";
import { dateLabel, setServiceDate, shiftDate, useServiceDate, withDate } from "@/lib/serviceDate";
import { realtime } from "@/lib/realtime";
import { Button, cx, Field, Input, Modal, Toaster } from "./ui";
import { ApprovalHost } from "./PlanViews";
import { setSession } from "@/lib/api";

type NavItem = { href: string; label: string; icon: React.ComponentType<{ className?: string }> };
const NAV: Record<Role, NavItem[]> = {
  manager: [
    { href: "/manager", label: "Overview", icon: LayoutDashboard },
    { href: "/manager/board", label: "Live Workshop", icon: CalendarClock },
    { href: "/manager/appointments", label: "Appointments & ROs", icon: ClipboardList },
    { href: "/manager/recovery", label: "Recovery", icon: ShieldAlert },
    { href: "/manager/customers", label: "Customers", icon: Contact },
    { href: "/manager/team", label: "Team & Bays", icon: Users },
    { href: "/manager/parts", label: "Parts", icon: Package },
    { href: "/manager/messages", label: "Messages", icon: MessageSquare },
    { href: "/manager/billing", label: "Billing & Accounts", icon: Receipt },
    { href: "/manager/impact", label: "Impact & History", icon: Gauge },
  ],
  technician: [
    { href: "/tech", label: "My Day", icon: Home },
    { href: "/tech/jobs", label: "My Jobs", icon: Wrench },
    { href: "/tech/availability", label: "Availability", icon: Timer },
    { href: "/tech/alerts", label: "Alerts", icon: Bell },
  ],
  parts: [
    { href: "/parts", label: "Requests", icon: ClipboardList },
    { href: "/parts/stock", label: "Stock & Deliveries", icon: Boxes },
    { href: "/parts/alerts", label: "Alerts", icon: Bell },
  ],
  customer: [
    { href: "/customer", label: "Home", icon: Home },
    { href: "/customer/vehicles", label: "My Vehicles", icon: Car },
    { href: "/customer/book", label: "Book Service", icon: CalendarClock },
    { href: "/customer/appointments", label: "Appointments", icon: ClipboardList },
    { href: "/customer/approvals", label: "Approvals", icon: CheckSquare },
    { href: "/customer/messages", label: "Messages", icon: MessageSquare },
    { href: "/customer/bills", label: "Bills & Payments", icon: Wallet },
    { href: "/customer/profile", label: "Profile", icon: UserRound },
  ],
};
const SHORT: Record<string, string> = { "My Day": "Today", "My Jobs": "Jobs", "My Vehicles": "Vehicles", "Book Service": "Book", "Bills & Payments": "Bills", "Stock & Deliveries": "Stock" };
const ROLE_LABEL: Record<Role, string> = { manager: "Manager", technician: "Technician", parts: "Parts Counter", customer: "Customer" };

interface Notif { id: number; title: string; body: string; read: boolean; requires_ack: boolean; acked: boolean; at: string; type: string; data?: { href?: string } | null }

export function AppShell({ role, children }: { role: Role; children: React.ReactNode }) {
  const router = useRouter();
  const path = usePathname();
  const [user, setUser] = useState<SessionUser | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [bellOpen, setBellOpen] = useState(false);
  // in-app banner for the newest unread notification; dismissed ids are remembered so it never repeats
  const [bannerSeen, setBannerSeenState] = useState<number>(() => {
    if (typeof window === "undefined") return 0;
    return Number(window.sessionStorage.getItem("tq_banner_seen") || 0);
  });
  const setBannerSeen = (id: number) => { setBannerSeenState((p) => { const v = Math.max(p, id); try { window.sessionStorage.setItem("tq_banner_seen", String(v)); } catch {} return v; }); };
  const rt = useRealtimeStatus();
  const clock = useApi<{ label: string; date_label: string; date: string; time_source: string }>(user ? "/clock" : null, ["clock."]);
  const sdate = useServiceDate();
  const [pwOpen, setPwOpen] = useState(false);
  const notifs = useApi<{ items: Notif[]; unread: number }>(user ? "/notifications" : null, ["*"]);

  useEffect(() => {
    const u = getUser();
    if (!u) { router.replace(`/login?next=${encodeURIComponent(path)}`); return; }
    if (u.role !== role) { router.replace(homeFor(u.role)); return; }
    setUser(u);
    realtime().start();
    return () => {};
  }, [role, router, path]);

  useEffect(() => {
    const h = () => { toast("Your session ended. Please sign in again.", "warning"); realtime().stop(); clearSession(); router.replace("/login?expired=1"); };
    window.addEventListener("tq:session-expired", h);
    return () => window.removeEventListener("tq:session-expired", h);
  }, [router]);

  // keep the displayed clock ticking between server polls
  useEffect(() => {
    if (!user) return;
    const id = setInterval(() => clock.reload(), 20000);
    return () => clearInterval(id);
  }, [user, clock]);

  const nav = NAV[role];
  const isTouch = role === "technician" || role === "customer";
  const lastSync = rt.lastSync ? new Date(rt.lastSync).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: true }) : "—";
  const active = useMemo(() => nav.filter((n) => path === n.href || (n.href !== nav[0].href && path.startsWith(n.href))).pop() || nav[0], [nav, path]);

  if (!user) return <div className="p-8 text-sm text-slate-500">Loading…</div>;

  const logout = () => { realtime().stop(); clearSession(); router.replace("/login"); };
  const markAll = async () => { await api("/notifications/read-all", { method: "POST" }); notifs.reload(); };
  const openNotif = async (n: Notif) => {
    if (!n.read) await api(`/notifications/${n.id}/read`, { method: "POST" }).catch(() => null);
    setBannerSeen(n.id);
    setBellOpen(false);
    notifs.reload();
    if (n.data?.href) router.push(n.data.href);
  };
  const banner = (notifs.data?.items || []).find((n) => !n.read && n.id > bannerSeen);
  const ack = async (n: Notif) => { await api(`/notifications/${n.id}/${n.requires_ack ? "ack" : "read"}`, { method: "POST" }); notifs.reload(); };

  return (
    <div className="flex min-h-screen bg-sand-50">
      <aside className={cx("sticky top-0 hidden h-screen shrink-0 flex-col border-r border-brand-800 bg-brand-700 transition-all md:flex", collapsed ? "w-16" : "w-60")}>
        <div className="flex h-14 items-center gap-2 border-b border-brand-600 px-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sand text-sm font-bold text-brand-800">BS</div>
          {!collapsed && <div className="leading-tight"><div className="text-sm font-semibold text-sand">BaySync</div><div className="text-[11px] text-brand-300">{ROLE_LABEL[role]} portal</div></div>}
        </div>
        <nav className="flex-1 space-y-0.5 overflow-y-auto p-2" aria-label="Main">
          {nav.map((n) => {
            const Icon = n.icon;
            const on = active.href === n.href;
            return (
              <Link key={n.href} href={withDate(n.href, sdate)} title={n.label}
                className={cx("flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium", on ? "bg-sand text-brand-800" : "text-brand-100 hover:bg-brand-600 hover:text-white")}>
                <Icon className="h-4 w-4 shrink-0" />{!collapsed && n.label}
              </Link>
            );
          })}
        </nav>
        <button className="m-2 flex items-center justify-center gap-2 rounded-lg p-2 text-xs text-brand-200 hover:bg-brand-600" onClick={() => setCollapsed(!collapsed)} aria-label="Toggle sidebar">
          {collapsed ? <ChevronRight className="h-4 w-4" /> : <><ChevronLeft className="h-4 w-4" />Collapse</>}
        </button>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-slate-200 bg-white/95 px-4 backdrop-blur">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-600 text-sm font-bold text-white md:hidden">BS</div>
            <h2 className="truncate text-sm font-semibold text-slate-800">{active.label}</h2>
          </div>
          <div className="flex items-center gap-2 sm:gap-3">
            <div className="hidden items-center gap-1.5 text-xs text-slate-600 sm:flex" title="Server (dealership) time">
              <Clock3 className="h-3.5 w-3.5" />
              <span className="font-medium">{clock.data?.label ?? "—"}</span>
              <span className="text-slate-400">{clock.data?.date_label}</span>
            </div>
            <span title={`Last sync ${lastSync}`} className={cx("inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium",
              rt.status === "live" ? "bg-emerald-50 text-emerald-700" : rt.status === "reconnecting" ? "bg-amber-50 text-amber-700" : "bg-rose-50 text-rose-700")}>
              <span className={cx("h-2 w-2 rounded-full", rt.status === "live" ? "bg-emerald-500" : rt.status === "reconnecting" ? "animate-pulse bg-amber-500" : "bg-rose-500")} />
              {rt.status === "live" ? "Live" : rt.status === "reconnecting" ? "Reconnecting" : "Offline"}
            </span>
            <div className="relative">
              <button className="relative rounded-lg p-2 text-slate-600 hover:bg-slate-100" onClick={() => setBellOpen(!bellOpen)} aria-label="Notifications">
                <Bell className="h-5 w-5" />
                {!!notifs.data?.unread && <span className="absolute -right-0.5 -top-0.5 min-w-[18px] rounded-full bg-rose-600 px-1 text-center text-[10px] font-bold text-white">{notifs.data.unread}</span>}
              </button>
              {bellOpen && (
                <div className="absolute right-0 top-11 z-40 w-[22rem] max-w-[92vw] rounded-xl border bg-white shadow-xl">
                  <div className="flex items-center justify-between border-b px-3 py-2">
                    <span className="text-sm font-semibold">Notifications</span>
                    <button className="text-xs text-brand-700 hover:underline" onClick={markAll}>Mark all read</button>
                  </div>
                  <ul className="max-h-96 overflow-y-auto">
                    {(notifs.data?.items || []).length === 0 && <li className="p-4 text-center text-sm text-slate-500">No notifications yet</li>}
                    {(notifs.data?.items || []).slice(0, 25).map((n) => (
                      <li key={n.id} className={cx("border-b px-3 py-2 text-sm last:border-0", !n.read && "bg-brand-50/50")}>
                        <div className="flex items-start justify-between gap-2">
                          <button className="text-left font-medium text-slate-800 hover:underline" onClick={() => openNotif(n)}>{n.title}</button>
                          {(!n.read || (n.requires_ack && !n.acked)) && (
                            <button className="shrink-0 text-xs font-medium text-brand-700 hover:underline" onClick={() => ack(n)}>{n.requires_ack && !n.acked ? "Acknowledge" : "Mark read"}</button>
                          )}
                        </div>
                        <div className="whitespace-pre-line text-xs text-slate-600">{n.body}</div>
                        <div className="mt-0.5 text-[11px] text-slate-400">{n.at}{n.acked ? " · acknowledged" : ""}</div>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            <div className="hidden text-right text-xs leading-tight sm:block">
              <div className="font-medium text-slate-800">{user.name}</div>
              <div className="text-slate-500">{ROLE_LABEL[role]}</div>
            </div>
            <Button variant="ghost" size="sm" onClick={() => setPwOpen(true)} aria-label="Change password" title="Change password"><KeyRound className="h-4 w-4" /></Button>
            <Button variant="ghost" size="sm" onClick={logout} aria-label="Sign out"><LogOut className="h-4 w-4" /></Button>
          </div>
        </header>
        {(role === "manager" || role === "parts" || (role === "technician" && path === "/tech/jobs")) && clock.data && <DateBar today={clock.data.date} selected={sdate} />}
        {rt.status !== "live" && (
          <div className="border-b border-amber-200 bg-amber-50 px-4 py-1.5 text-xs text-amber-800">
            {rt.status === "reconnecting" ? "Reconnecting to live updates… data shown may be stale; schedule publication is blocked until live." : "Offline – showing last loaded data."}
          </div>
        )}
        {banner && (
          <div role="status" className="mx-3 mt-2 flex items-start gap-3 rounded-xl border border-brand-300 bg-white p-3 shadow-lg sm:mx-5">
            <button className="min-w-0 flex-1 text-left" onClick={() => openNotif(banner)}>
              <div className="text-sm font-semibold text-slate-900">{banner.title}</div>
              <div className="line-clamp-2 text-xs text-slate-600">{banner.body}</div>
              {banner.data?.href && <div className="mt-0.5 text-xs font-medium text-brand-700">Tap to open</div>}
            </button>
            <button className="shrink-0 text-xs text-slate-500 hover:underline" onClick={() => setBannerSeen(banner.id)} aria-label="Dismiss">Dismiss</button>
          </div>
        )}
        <main className={cx("flex-1 p-3 sm:p-5", isTouch && "pb-24 md:pb-5")}>{children}</main>
      </div>

      {isTouch && (
        <nav className="fixed inset-x-0 bottom-0 z-30 flex justify-around border-t bg-white py-1 md:hidden" aria-label="Mobile">
          {nav.slice(0, 5).map((n) => {
            const Icon = n.icon;
            const on = active.href === n.href;
            return (
              <Link key={n.href} href={n.href} className={cx("flex min-w-[56px] flex-col items-center gap-0.5 rounded-lg px-2 py-1.5 text-[11px] font-medium", on ? "text-brand-700" : "text-slate-500")}>
                <Icon className="h-5 w-5" />{SHORT[n.label] ?? n.label.split(" ")[0]}
              </Link>
            );
          })}
        </nav>
      )}
      {!isTouch && (
        <nav className="fixed inset-x-0 bottom-0 z-30 flex gap-1 overflow-x-auto border-t bg-white px-2 py-1 md:hidden" aria-label="Mobile">
          {nav.map((n) => <Link key={n.href} href={withDate(n.href, sdate)} className={cx("whitespace-nowrap rounded px-2 py-1 text-xs", active.href === n.href ? "bg-brand-50 text-brand-700" : "text-slate-600")}>{n.label}</Link>)}
        </nav>
      )}
      <Toaster />
      {role === "manager" && <ApprovalHost />}
      <ChangePassword open={pwOpen} onClose={() => setPwOpen(false)} />
    </div>
  );
}

function DateBar({ today, selected }: { today: string; selected: string | null }) {
  const d = selected ?? today;
  const rel = d === today ? "Today" : d < today ? "Past day — actual history" : "Future day — bookings and planning";
  return (
    <div className={cx("flex flex-wrap items-center gap-2 border-b px-4 py-1.5 text-xs",
      d === today ? "border-slate-200 bg-white" : "border-brand-200 bg-brand-50 text-brand-800")}>
      <span className="font-semibold">Service date</span>
      <button className="rounded border bg-white px-2 py-0.5 hover:bg-slate-50" onClick={() => setServiceDate(shiftDate(d, -1), today)}>‹ Previous day</button>
      <button className={cx("rounded border px-2 py-0.5", d === today ? "bg-brand-600 text-white" : "bg-white hover:bg-slate-50")} onClick={() => setServiceDate(null, today)}>Today</button>
      <button className="rounded border bg-white px-2 py-0.5 hover:bg-slate-50" onClick={() => setServiceDate(shiftDate(d, 1), today)}>Next day ›</button>
      <input type="date" aria-label="Pick a date" className="rounded border px-1.5 py-0.5" value={d}
        onChange={(e) => e.target.value && setServiceDate(e.target.value, today)} />
      <span className="font-medium">{dateLabel(d)}</span>
      <span className="text-slate-500">· {rel}</span>
    </div>
  );
}

function ChangePassword({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [cur, setCur] = useState("");
  const [nw, setNw] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      const r = await api<{ token: string; user: SessionUser }>("/auth/change-password", { body: { current_password: cur, new_password: nw } });
      setSession(r.token, r.user);
      realtime().stop(); realtime().start();
      toast("Password changed. Other sessions were signed out.", "success");
      setCur(""); setNw(""); onClose();
    } catch (e) {
      toast(e instanceof Error ? e.message : "Could not change password", "error");
    } finally { setBusy(false); }
  };
  return (
    <Modal open={open} onClose={onClose} title="Change password" footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} disabled={!cur || nw.length < 8} onClick={save}>Change password</Button></>}>
      <div className="space-y-3">
        <Field label="Current password"><Input type="password" autoComplete="current-password" value={cur} onChange={(e) => setCur(e.target.value)} /></Field>
        <Field label="New password" hint="8+ characters with at least one letter and one digit"><Input type="password" autoComplete="new-password" value={nw} onChange={(e) => setNw(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}
