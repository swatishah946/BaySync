"use client";
import { Bot, MessageSquare, Send } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { toast, useAction } from "@/lib/hooks";
import { Button, Input, cx } from "./ui";

interface Action { type: string; quote_id?: number; ro_id?: number; offer_id?: number; time?: string; label?: string; preferred?: string }
interface Reply { text: string; source: string; actions?: Action[]; ro_id?: number; vehicle?: string; as_of?: string; choices?: { ro_id: number; label: string }[] }
interface Msg { who: "me" | "bot"; text: string; reply?: Reply }

const SUGGEST = ["What is the current status of my car?", "Why did my pickup change?", "Can I see the photo?", "What is this extra charge for?", "Can I choose tomorrow?"];

/** 'Ask about my service': answers only from this customer's own visit; any request needs an explicit confirmation. */
export function AskService({ roId }: { roId?: number }) {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [q, setQ] = useState("");
  const [ro, setRo] = useState<number | undefined>(roId);
  const { busy, run } = useAction();
  const ask = async (question: string, forRo = ro) => {
    if (!question.trim()) return;
    setMsgs((m) => [...m, { who: "me", text: question }]);
    setQ("");
    const r = await run(() => api<Reply>("/customer/assistant", { body: { question, ro_id: forRo, previous: msgs.slice(-4).map(m => m.text).join("\n").slice(-1700) } }));
    if (r) { if (r.ro_id) setRo(r.ro_id); setMsgs((m) => [...m, { who: "bot", text: r.text, reply: r }]); }
    else setMsgs((m) => [...m, { who: "bot", text: "The assistant is not available right now. Please message your advisor." }]);
  };
  const confirmDeadline = async (a: Action) => {
    const r = await run(() => api<{ status: string; message: string }>(`/customer/ros/${a.ro_id}/deadline-request`, { body: { time: a.time, confirm: true } }));
    if (r) { setMsgs((m) => [...m, { who: "bot", text: r.message }]); toast("Request sent to the workshop", "success"); }
  };
  const confirmReschedule = async (a: Action) => {
    const r = await run(() => api<{ message: string }>(`/customer/ros/${a.ro_id}/reschedule-request`, { body: { preferred: a.preferred || "Another day", confirm: true } }));
    if (r) { setMsgs((m) => [...m, { who: "bot", text: r.message }]); toast("Request sent to the service desk", "success"); }
  };
  return (
    <div className="rounded-xl border bg-white p-3">
      <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-800"><Bot className="h-4 w-4 text-brand-600" />Chat about this visit</div>
      <div className="max-h-80 space-y-2 overflow-y-auto">
        {msgs.length === 0 && <div className="flex flex-wrap gap-1.5">{SUGGEST.map((s) => <button key={s} onClick={() => ask(s)} className="rounded-full border px-2.5 py-1 text-xs text-slate-700 hover:bg-brand-50">{s}</button>)}</div>}
        {msgs.map((m, i) => (
          <div key={i} className={cx("max-w-[90%] rounded-lg px-3 py-2 text-sm", m.who === "me" ? "ml-auto bg-brand-600 text-white" : "bg-slate-100 text-slate-800")}>
            <div className="whitespace-pre-line">{m.text}</div>
            {m.reply?.choices && <div className="mt-1 flex flex-wrap gap-1">{m.reply.choices.map((c) => <Button key={c.ro_id} size="sm" variant="secondary" onClick={() => { setRo(c.ro_id); void ask(msgs.filter((x) => x.who === "me").slice(-1)[0]?.text || "Why did my pickup change?", c.ro_id); }}>{c.label}</Button>)}</div>}
            {m.reply && <div className="mt-1.5 flex flex-wrap gap-1.5">
              {(m.reply.actions ?? []).map((a, j) => a.type === "review_quote" ? <Link key={j} href="/customer/approvals"><Button size="sm">Review quote</Button></Link>
                : a.type === "review_offer" ? <Link key={j} href={`/customer/offers/${a.offer_id}`}><Button size="sm">See the offered time</Button></Link>
                : a.type === "confirm_reschedule" ? <Button key={j} size="sm" busy={busy} onClick={() => confirmReschedule(a)}>{a.label}</Button>
                : a.type === "confirm_deadline" ? <Button key={j} size="sm" busy={busy} onClick={() => confirmDeadline(a)}>{a.label}</Button>
                : a.type === "message_advisor" ? <Link key={j} href={`/customer/messages${m.reply!.ro_id ? `?ro=${m.reply!.ro_id}` : ""}`}><Button size="sm" variant="ghost"><MessageSquare className="h-3.5 w-3.5" />Message advisor</Button></Link>
                : a.type === "book" ? <Link key={j} href="/customer/book"><Button size="sm" variant="secondary">Book a service</Button></Link> : null)}
            </div>}
            {m.reply?.as_of && <div className="mt-1 text-[10px] text-slate-500">Based on your visit data at {m.reply.as_of}{m.reply.source === "gemini" ? " · worded by Gemini" : m.reply.source === "selected" ? " · visit facts selected by Gemini" : ""}</div>}
          </div>
        ))}
      </div>
      <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); void ask(q); }}>
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about your pickup, charges or a deadline" aria-label="Your question" />
        <Button type="submit" busy={busy} disabled={!q.trim()} aria-label="Ask"><Send className="h-4 w-4" /></Button>
      </form>
      <p className="mt-1 text-[10px] text-slate-500">Answers come from your own visit records. Approving work, paying or changing a booking always needs your own tap on that screen.</p>
    </div>
  );
}
