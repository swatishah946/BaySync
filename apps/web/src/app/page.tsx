"use client";
import { BellRing, CalendarPlus, Camera, CarFront, CheckCircle2, Clock, MapPin, Phone, Search, Radio, ShieldCheck, Sparkles, UserCog, Users, Zap, CalendarClock } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, getUser, homeFor } from "@/lib/api";

interface Meta { configured: boolean; name: string; tagline?: string; address?: string | null; contact: { phone?: string | null; email?: string | null };
  hours: { day: string; label: string; open: boolean }[]; open_now?: boolean; today?: string;
  services?: { name: string; minutes: number }[] }

const STEPS = [
  { icon: CalendarPlus, title: "Book a slot", body: "Choose your services and a time that suits you. Only times the workshop can really keep are offered." },
  { icon: CarFront, title: "Drop off your car", body: "The team checks you in, assigns a qualified technician and a bay, and confirms your pickup time." },
  { icon: Camera, title: "Follow the work", body: "See each job as it starts and finishes, with inspection photos and any extra work to approve." },
  { icon: CheckCircle2, title: "Pay and pick up", body: "Get a clear bill, pay online or at the desk, and collect your car when it is ready." },
];
const PROMISES = [
  { icon: BellRing, title: "Honest pickup times", body: "If a part is late or a technician is away, the workshop replans and you see the new time straight away." },
  { icon: ShieldCheck, title: "Nothing extra without your yes", body: "Additional repairs are sent to you with photos and a price. Work starts only after you approve." },
  { icon: Clock, title: "Less waiting at the desk", body: "Your history, cars and bills stay in one place, so check-in and pickup take minutes." },
];
const FEATURES = [
  { icon: CalendarClock, title: "Smart scheduling", body: "Every job is matched to a technician with the right skills and certifications and a bay with the right equipment, within shifts and breaks." },
  { icon: Zap, title: "Instant recovery plans", body: "A late part, a no-show, a walk-in or a technician on leave triggers new plans in seconds, built by an OR-Tools optimiser." },
  { icon: ShieldCheck, title: "Rule-checked decisions", body: "A Guardian rule gate rejects any plan that breaks a hard rule, and a risk simulation shows each plan's chance of finishing on time." },
  { icon: Sparkles, title: "AI explanations with Gemini", body: "Plain-language briefings for the manager, photo findings for technicians and a chat about the visit for customers, always checked against real data." },
  { icon: Users, title: "People stay in control", body: "Managers approve or undo plans, and customers accept or decline new times from their phone. Every action is recorded." },
  { icon: Radio, title: "Live on every screen", body: "Manager, technician, parts counter and customer see the same up-to-date picture the moment anything changes." },
];
const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

export default function Home() {
  const [m, setM] = useState<Meta | null>(null);
  const [signedIn, setSignedIn] = useState<string | null>(null);
  useEffect(() => {
    api<Meta>("/meta").then(setM).catch(() => setM(null));
    const u = getUser();
    if (u) setSignedIn(homeFor(u.role));
  }, []);
  const name = m?.name ?? "Service centre";
  const services = m?.services ?? [];
  const openDays = (m?.hours ?? []).filter((h) => h.open).length;
  const todayName = m?.today ? DAY_NAMES[new Date(`${m.today}T12:00:00`).getDay()] : null;
  const todayHours = todayName ? (m?.hours ?? []).find((h) => h.day.toLowerCase().startsWith(todayName.toLowerCase().slice(0, 3))) : undefined;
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
            <p className="inline-flex items-center gap-2 rounded-full bg-brand-800 px-3 py-1 text-xs font-medium text-brand-100">
              <Sparkles className="h-3.5 w-3.5" />AI-assisted service scheduling</p>
            <h1 className="mt-4 max-w-lg text-4xl font-semibold leading-tight tracking-tight sm:text-5xl">Your service visit, from booking to pickup.</h1>
            <p className="mt-4 max-w-md leading-relaxed text-brand-100">Book online, follow your car through the workshop, approve extra work from your phone and get an honest pickup time that updates when plans change.</p>
            <div className="mt-6 flex flex-wrap gap-3">
              <Link href={signedIn === "/customer" ? "/customer/book" : "/login?as=customer&next=/customer/book"}
                className="inline-flex items-center gap-2 rounded-lg bg-sand-50 px-4 py-2.5 text-sm font-semibold text-brand-900 hover:bg-white">
                <CalendarPlus className="h-4 w-4" />Book a service</Link>
              <Link href={signedIn === "/customer" ? "/customer" : "/login?as=customer&next=/customer"}
                className="inline-flex items-center gap-2 rounded-lg border border-brand-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-brand-800">
                <Search className="h-4 w-4" />Track my service</Link>
            </div>
          </div>
          <aside className="border-t border-brand-600 bg-brand-800 p-6 sm:p-9 lg:border-l lg:border-t-0" aria-label="Workshop status">
            <div className="rounded-2xl bg-sand-50 p-5 text-brand-900">
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium uppercase tracking-wide text-brand-700">Workshop today</p>
                {m?.open_now !== undefined && <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${m.open_now ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-700"}`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${m.open_now ? "bg-emerald-600" : "bg-slate-500"}`} />{m.open_now ? "Open now" : "Closed now"}</span>}
              </div>
              <h2 className="mt-2 text-xl font-semibold">{name}</h2>
              <p className="mt-1 text-sm text-slate-600">{todayHours ? `Today: ${todayHours.label}` : m?.tagline ?? "Car servicing and repairs"}</p>
              <div className="mt-4 grid grid-cols-2 gap-3 border-t border-brand-200 pt-4 text-sm">
                <div><div className="text-2xl font-semibold text-brand-700">{services.length || "—"}</div><div className="text-xs text-slate-600">services offered</div></div>
                <div><div className="text-2xl font-semibold text-brand-700">{openDays || "—"}</div><div className="text-xs text-slate-600">days open a week</div></div>
              </div>
              {services.length > 0 && <div className="mt-4 flex flex-wrap gap-1.5">
                {services.slice(0, 6).map((x) => <span key={x.name} className="rounded-full bg-brand-100 px-2.5 py-1 text-xs text-brand-800">{x.name}</span>)}
                {services.length > 6 && <span className="rounded-full px-2 py-1 text-xs text-slate-500">+{services.length - 6} more</span>}
              </div>}
            </div>
          </aside>
        </section>
        <section className="mt-8">
          <h2 className="text-lg font-semibold text-slate-800">How your visit works</h2>
          <ol className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {STEPS.map((st, i) => (
              <li key={st.title} className="rounded-xl border bg-white p-4">
                <div className="flex items-center gap-2"><span className="flex h-7 w-7 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white">{i + 1}</span>
                  <st.icon className="h-4 w-4 text-brand-600" /></div>
                <div className="mt-3 font-semibold text-slate-800">{st.title}</div>
                <p className="mt-1 text-sm leading-relaxed text-slate-600">{st.body}</p>
              </li>
            ))}
          </ol>
        </section>
        <section className="mt-8 grid gap-3 lg:grid-cols-3">
          {PROMISES.map((p) => (
            <div key={p.title} className="flex gap-3 rounded-xl bg-brand-50 p-4">
              <p.icon className="mt-0.5 h-5 w-5 shrink-0 text-brand-700" />
              <div><div className="font-semibold text-brand-900">{p.title}</div><p className="mt-1 text-sm leading-relaxed text-slate-700">{p.body}</p></div>
            </div>
          ))}
        </section>
        <section className="mt-10 overflow-hidden rounded-2xl bg-brand-900 p-6 text-white sm:p-8">
          <p className="text-xs font-medium uppercase tracking-wide text-brand-200">What powers BaySync</p>
          <h2 className="mt-1 text-2xl font-semibold">A workshop that replans itself in seconds</h2>
          <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map((f) => (
              <div key={f.title} className="rounded-xl bg-brand-800 p-4">
                <f.icon className="h-5 w-5 text-brand-200" />
                <div className="mt-3 font-semibold">{f.title}</div>
                <p className="mt-1 text-sm leading-relaxed text-brand-100">{f.body}</p>
              </div>
            ))}
          </div>
        </section>
        <p className="mt-6 text-sm text-slate-600">New here? <Link href="/register" className="font-medium text-brand-700 hover:underline">Create an account</Link> to book online.</p>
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
