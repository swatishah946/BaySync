"use client";
import { Send, Sparkles } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { LeaveDecision } from "./LeaveDecision";
import { OfferPanel } from "./OfferPanel";
import { Badge, Button, Card, Input, Loading, cx } from "./ui";

interface Action { label: string; href?: string; kind: string; ro_id?: number; leave_id?: number; case_id?: number }
interface Item { key: string; who: string; headline: string; why: string; owner: string; owner_label: string; kind: string; action: Action; when: string; also: string[] }
interface Brief {
  date: string; date_label: string; relative: string; version: number; as_of: string; mine: Item[]; others: Item[];
  headline: string; others_line: string; quiet: boolean; quiet_line: string | null; facts_hash: string;
  published_by: { version: number; by: string | null; at: string } | null;
}
interface AiStage { stale: boolean; facts_hash: string; source?: string; ai_outcome?: string; summary?: string | null; items?: Record<string, string> }
interface Answer { answer: string; source: string; actions: Action[]; as_of: string }

const QUESTIONS = ["Show the current schedule", "Which customers need me to act now?", "Why can't Neha's car be finished today?", "What changed since the last published plan?"];

/** 'What needs my attention?' — stage 1 = backend facts and actions; stage 2 = optional Gemini wording for the SAME
 *  facts (rejected if the facts changed meanwhile, so stale wording never overwrites a newer briefing). */
export function Briefing({ date, leaveFromUrl }: { date: string | null; leaveFromUrl?: number | null }) {
  const path = `/manager/briefing${date ? `?date=${date}` : ""}`;
  const b = useApi<Brief>(path, ["leave.", "offer.", "disruption.", "schedule.", "quote.", "finding.", "technician.", "notification."]);
  const [ai, setAi] = useState<AiStage | null>(null);
  const [leave, setLeave] = useState<number | null>(leaveFromUrl ?? null);
  const [offer, setOffer] = useState<{ ro: number; who: string } | null>(null);
  const [q, setQ] = useState("");
  const [turns, setTurns] = useState<{ question: string; reply: Answer; date: string | null }[]>([]);
  const { busy, run } = useAction();
  const hashRef = useRef<string | null>(null);

  useEffect(() => { if (leaveFromUrl) setLeave(leaveFromUrl); }, [leaveFromUrl]);
  useEffect(() => {
    const h = b.data?.facts_hash;
    if (!h) return;
    hashRef.current = h;
    setAi(null);
    const t = setTimeout(async () => {
      const r = await api<AiStage>(`/manager/briefing/ai?facts_hash=${h}${date ? `&date=${date}` : ""}`).catch(() => null);
      if (r && !r.stale && r.facts_hash === hashRef.current) setAi(r);        // never apply wording for older facts
      else if (r?.stale) void b.reload();
    }, 400);
    return () => clearTimeout(t);
  }, [b.data?.facts_hash]); // eslint-disable-line react-hooks/exhaustive-deps

  const ask = async (question: string) => {
    if (busy) return;
    setQ("");
    const r = await run(() => api<Answer>("/manager/briefing/ask", { body: { question, date, previous: turns.filter(t => t.date === date).slice(-2).map(t => t.question + "\n" + t.reply.answer).join("\n").slice(-1700) } }));
    if (r) setTurns(t => [...t, { question, reply: r, date }]);
  };
  const act = (a: Action, who: string) => {
    if (a.kind === "leave" && a.leave_id) return setLeave(a.leave_id);
    if (a.kind === "offer" && a.ro_id) return setOffer({ ro: a.ro_id, who: who.split(" · ")[0] });
  };
  const ActionBtn = ({ a, who, small }: { a: Action; who: string; small?: boolean }) =>
    (a.kind === "leave" || a.kind === "offer") ? <Button size="sm" variant={small ? "secondary" : "primary"} onClick={() => act(a, who)}>{a.label}</Button>
      : <Link href={a.href || "#"}><Button size="sm" variant={small ? "secondary" : "primary"}>{a.label}</Button></Link>;

  if (!b.data) return <Card title="What needs my attention?">{b.error ? <div className="text-sm text-rose-700">{b.error}</div> : <Loading />}</Card>;
  const x = b.data;
  const row = (i: Item, mine: boolean) => (
    <li key={i.key} className={cx("rounded-lg border p-3", mine ? "border-brand-200 bg-white" : "bg-slate-50")}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-semibold text-slate-900">{i.who} <span className="font-normal text-slate-700">— {i.headline}</span></div>
          <div className="mt-0.5 text-sm text-slate-700">{ai?.items?.[i.key] ?? i.why}</div>
          {i.also.length > 0 && <div className="mt-0.5 text-[11px] text-slate-500">Also for this visit: {i.also.join("; ")}</div>}
          <div className="mt-1 flex flex-wrap gap-1.5 text-[11px]"><Badge tone={mine ? "teal" : "slate"}>Next: {i.owner_label}</Badge><Badge tone="amber">{i.when}</Badge></div>
        </div>
        <ActionBtn a={i.action} who={i.who} small={!mine} />
      </div>
    </li>
  );
  return (
    <Card title={<span className="flex items-center gap-2">What needs my attention? <span className="text-xs font-normal text-slate-500">{x.date_label}{x.relative !== "today" ? ` (${x.relative})` : ""}</span></span>}
      actions={<span className="text-[11px] text-slate-500">as of {x.as_of} · schedule v{x.version}{x.published_by?.by ? ` by ${x.published_by.by}` : ""}</span>}>
      <div className="space-y-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <div className="text-lg font-semibold text-slate-900">{x.headline}</div>
          <div className="text-sm text-slate-600">{x.others_line}</div>
        </div>
        {ai?.summary && <div className="flex items-start gap-1.5 rounded-lg bg-brand-50 p-2 text-sm text-brand-900"><Sparkles className="mt-0.5 h-4 w-4 shrink-0" />{ai.summary}</div>}
        {x.quiet ? <div className="rounded-lg bg-slate-50 p-3 text-sm text-slate-700">{x.quiet_line}</div> : <>
          {x.mine.length > 0 && <ul className="space-y-2">{x.mine.map((i) => row(i, true))}</ul>}
          {x.others.length > 0 && <details open={x.mine.length === 0}><summary className="cursor-pointer text-xs font-semibold uppercase tracking-wide text-slate-500">Waiting on other people ({x.others.length})</summary><ul className="mt-2 space-y-2">{x.others.map((i) => row(i, false))}</ul></details>}
        </>}
        <div className="border-t pt-3">
          <div className="mb-1.5 flex flex-wrap gap-1.5">{QUESTIONS.map((s) => <button key={s} onClick={() => ask(s)} className="rounded-full border px-2.5 py-1 text-xs text-slate-700 hover:bg-brand-50">{s}</button>)}</div>
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (q.trim()) void ask(q); }}>
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about today's decisions" aria-label="Ask the briefing" />
            <Button type="submit" busy={busy} disabled={!q.trim()} aria-label="Ask"><Send className="h-4 w-4" /></Button>
          </form>
          {turns.filter(t => t.date === date).map(({ question, reply: ans }, index) => <div key={index} className="mt-2 rounded-lg bg-slate-50 p-3 text-sm">
            <div className="mb-1 font-semibold">{question}</div>
            <div className="whitespace-pre-line">{ans.answer}</div>
            {ans.actions.length > 0 && <div className="mt-2 flex flex-wrap gap-1.5">{ans.actions.map((a, k) => <ActionBtn key={k} a={a} who={a.label} small />)}</div>}
            <div className="mt-1 text-[10px] text-slate-500">Facts from the workshop records at {ans.as_of} · {ans.source === "gemini" ? "worded by Gemini" : ans.source === "selected" ? "records selected by Gemini" : "workshop records"}</div>
          </div>)}
        </div>
        <div className="text-[10px] text-slate-500">{ai ? (ai.source === "gemini" ? "Explanations worded by Gemini from the facts above; actions come from the backend." : `Backend wording${ai.ai_outcome && ai.ai_outcome !== "fallback:no_key" ? ` (Gemini unavailable: ${ai.ai_outcome.replace("fallback:", "")})` : ""}.`) : "Backend facts. Checking for clearer wording…"}</div>
      </div>
      <LeaveDecision id={leave} open={!!leave} onClose={() => setLeave(null)} onDone={() => void b.reload()} />
      <OfferPanel open={!!offer} roId={offer?.ro ?? null} customer={offer?.who} onClose={() => { setOffer(null); void b.reload(); }} />
    </Card>
  );
}

interface Metric { key: string; label: string; value: number | null; unit: string; numerator: number; denominator: number; definition: string }
export function Metrics({ date }: { date: string | null }) {
  const m = useApi<{ metrics: Metric[]; window_days: number }>(`/manager/metrics${date ? `?date=${date}` : ""}`, ["schedule.", "quote.", "ro."]);
  if (!m.data) return null;
  const fmt = (x: Metric) => x.value === null ? "—" : x.unit === "%" ? `${x.value}%` : x.unit === "paise" ? `₹${Math.round(x.value / 100).toLocaleString("en-IN")}` : `${x.value} min`;
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
      {m.data.metrics.map((x) => (
        <details key={x.key} className="rounded-xl border bg-white p-3">
          <summary className="cursor-pointer list-none">
            <div className="text-[11px] text-slate-500">{x.label}</div>
            <div className="text-xl font-semibold text-slate-900">{fmt(x)}</div>
            <div className="text-[11px] text-slate-500">{x.unit === "%" ? `${x.numerator} of ${x.denominator}` : x.unit === "min" ? `${x.denominator} plan(s)` : `${x.denominator} repair orders`} · definition</div>
          </summary>
          <p className="mt-1 text-[11px] text-slate-600">{x.definition}</p>
        </details>
      ))}
    </div>
  );
}
