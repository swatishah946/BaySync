"use client";
import { CalendarPlus, Clock, MapPin, Phone, Search, UserCog } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, getUser, homeFor } from "@/lib/api";

interface Meta { configured: boolean; name: string; tagline?: string; address?: string | null; contact: { phone?: string | null; email?: string | null };
  hours: { day: string; label: string; open: boolean }[]; open_now?: boolean }

export default function Home() {
  const [m, setM] = useState<Meta | null>(null);
  const [signedIn, setSignedIn] = useState<string | null>(null);
  useEffect(() => {
    api<Meta>("/meta").then(setM).catch(() => setM(null));
    const u = getUser();
    if (u) setSignedIn(homeFor(u.role));
  }, []);
  const name = m?.name ?? "Service centre";
  return (
    <div className="min-h-screen bg-sand-50">
      <header className="border-b border-brand-800 bg-brand-700">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-5 py-3">
          <div className="text-sand">
            <div className="text-base font-semibold">BaySync</div>
            <div className="text-xs text-brand-200">{name}</div>
          </div>
          <Link href={signedIn ?? "/login?as=staff"} className="inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium text-sand hover:bg-brand-600">
            <UserCog className="h-4 w-4" />{signedIn ? "Open my workspace" : "Staff sign in"}</Link>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-5 py-10">
        <section className="grid overflow-hidden rounded-3xl bg-brand-900 text-white lg:grid-cols-[1.25fr_1fr]">
          <div className="self-center px-6 py-9 sm:p-10">
            <h1 className="max-w-lg text-4xl font-semibold leading-tight tracking-tight sm:text-5xl">Your service visit, from booking to pickup.</h1>
            <p className="mt-4 max-w-md leading-relaxed text-brand-100">Follow your car’s progress, review inspection photos and see your latest pickup estimate in one place.</p>
          </div>
          <aside className="border-t border-brand-600 bg-brand-800 p-6 sm:p-9 lg:border-l lg:border-t-0" aria-label="Example service update">
            <div className="rounded-2xl bg-sand-50 p-5 text-brand-900">
              <p className="text-xs font-medium text-brand-700">Example service update</p>
              <h2 className="mt-2 text-xl font-semibold">Brake inspection</h2>
              <p className="mt-1 text-sm text-slate-600">The workshop received the part and revised the pickup estimate.</p>
              <div className="mt-4 flex flex-wrap gap-x-8 gap-y-2 border-t border-brand-200 pt-3 text-sm">
                <p>Earlier estimate<br /><span className="text-base">12:30 PM</span></p>
                <p>Updated estimate<br /><strong className="text-lg text-brand-700">12:10 PM</strong></p>
              </div>
            </div>
          </aside>
        </section>
        <div className="mt-6 grid gap-3 sm:grid-cols-2">
          <Link href={signedIn === "/customer" ? "/customer/book" : "/login?as=customer&next=/customer/book"} className="flex items-center gap-3 rounded-xl bg-brand-600 p-5 text-white shadow hover:bg-brand-700">
            <CalendarPlus className="h-7 w-7" /><div><div className="text-lg font-semibold">Book a service</div><div className="text-sm text-brand-100">Pick a date and time</div></div></Link>
          <Link href={signedIn === "/customer" ? "/customer" : "/login?as=customer&next=/customer"} className="flex items-center gap-3 rounded-xl border border-brand-300 bg-white p-5 text-brand-800 shadow-sm hover:border-brand-500">
            <Search className="h-7 w-7" /><div><div className="text-lg font-semibold">Track my service</div><div className="text-sm text-slate-600">Status, pickup time, approvals and bills</div></div></Link>
        </div>
        <p className="mt-3 text-sm text-slate-600">New here? <Link href="/register" className="font-medium text-brand-700 hover:underline">Create an account</Link> to book online.</p>
        <div className="mt-10 grid gap-4 sm:grid-cols-2">
          <section className="rounded-xl border bg-white p-5">
            <h2 className="flex items-center gap-2 font-semibold text-slate-800"><Clock className="h-4 w-4 text-brand-600" />Opening hours
              {m?.open_now !== undefined && <span className={`ml-auto rounded px-2 py-0.5 text-xs ${m.open_now ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-600"}`}>{m.open_now ? "Open now" : "Closed now"}</span>}</h2>
            <table className="mt-2 w-full text-sm">
              <tbody>{(m?.hours ?? []).map((h) => <tr key={h.day}><td className="py-0.5 text-slate-600">{h.day}</td><td className={h.open ? "text-slate-800" : "text-slate-400"}>{h.label}</td></tr>)}</tbody>
            </table>
          </section>
          <section className="rounded-xl border bg-white p-5 text-sm">
            <h2 className="flex items-center gap-2 font-semibold text-slate-800"><MapPin className="h-4 w-4 text-brand-600" />Visit or call us</h2>
            {m?.address && <p className="mt-2 text-slate-700">{m.address}</p>}
            {m?.contact.phone && <p className="mt-2 flex items-center gap-2 text-slate-700"><Phone className="h-4 w-4" /><a href={`tel:${m.contact.phone.replace(/\s/g, "")}`} className="hover:underline">{m.contact.phone}</a></p>}
            {m?.contact.email && <p className="mt-1 text-slate-700"><a href={`mailto:${m.contact.email}`} className="hover:underline">{m.contact.email}</a></p>}
            {!m?.address && !m?.contact.phone && !m?.contact.email && <p className="mt-2 text-slate-500">Contact details have not been published yet.</p>}
          </section>
        </div>
      </main>
      <footer className="mx-auto max-w-6xl border-t px-5 py-5 text-xs text-slate-600">BaySync · Built by Team Hersheys for Tek-Qubit</footer>
    </div>
  );
}
