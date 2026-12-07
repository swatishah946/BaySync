"use client";
import { ImagePlus, Send, Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, newKey, Role } from "@/lib/api";
import { toast, useAction, useApi } from "@/lib/hooks";
import { PhotoThumb, uploadPhoto } from "./Photo";
import { Badge, Button, Empty, Loading, Textarea, cx } from "./ui";

interface Thread { id: number; subject: string; customer: string | null; ro: string | null; ro_id: number | null; unread: number; last_message: string | null; last_at: string | null }
interface Msg { id: number; body: string; sender: string; sender_role: string; mine: boolean; internal: boolean; attachment_id: number | null; time_label: string; delivery: string }
interface ThreadDetail { id: number; subject: string; ro: string | null; customer: string | null; messages: Msg[] }

export function Chat({ role, initialRo }: { role: Role; initialRo?: number | null }) {
  const threads = useApi<Thread[]>("/messages/threads", ["message."]);
  const [active, setActive] = useState<number | null>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (!threads.data || opened.current) return;
    if (initialRo) {
      const t = threads.data.find((x) => x.ro_id === initialRo);
      if (t) setActive(t.id);
      else if (role === "manager" || role === "customer") {
        api<{ id: number }>("/messages/threads", { body: { ro_id: initialRo } }).then((r) => { setActive(r.id); threads.reload(); });
      }
    } else if (threads.data[0]) setActive(threads.data[0].id);
    opened.current = true;
  }, [threads.data, initialRo, role, threads]);
  return (
    <div className="grid h-[calc(100vh-170px)] min-h-[480px] overflow-hidden rounded-xl border bg-white md:grid-cols-[300px_1fr]">
      <div className={cx("border-r", active && "hidden md:block")}>
        <div className="border-b px-3 py-2 text-sm font-semibold">Conversations</div>
        {!threads.data ? <Loading /> : threads.data.length === 0 ? <div className="p-3"><Empty title="No conversations yet" body={role === "customer" ? "Open a conversation from an appointment." : "Customers' messages appear here."} /></div> : (
          <ul className="max-h-full overflow-y-auto">
            {threads.data.map((t) => (
              <li key={t.id}><button onClick={() => setActive(t.id)} className={cx("w-full border-b px-3 py-2 text-left text-sm hover:bg-slate-50", active === t.id && "bg-brand-50")}>
                <div className="flex items-center gap-2"><span className="truncate font-medium">{role === "manager" ? t.customer : t.subject}</span>{t.unread > 0 && <Badge tone="rose" className="ml-auto">{t.unread}</Badge>}</div>
                <div className="truncate text-xs text-slate-500">{t.ro ? `${t.ro} · ` : ""}{t.last_message ?? "No messages yet"}</div>
                <div className="text-[10px] text-slate-400">{t.last_at}</div>
              </button></li>
            ))}
          </ul>
        )}
      </div>
      {active ? <ThreadView id={active} role={role} onBack={() => setActive(null)} onRead={() => threads.reload()} /> : <div className="hidden items-center justify-center text-sm text-slate-500 md:flex">Select a conversation</div>}
    </div>
  );
}

function ThreadView({ id, role, onBack, onRead }: { id: number; role: Role; onBack: () => void; onRead: () => void }) {
  const t = useApi<ThreadDetail>(`/messages/threads/${id}`, ["message."]);
  const [body, setBody] = useState("");
  const [internal, setInternal] = useState(false);
  const [att, setAtt] = useState<number | null>(null);
  const { busy, run } = useAction();
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); if (t.data) onRead(); }, [t.data?.messages.length]); // eslint-disable-line
  const send = async () => {
    if (!body.trim() && !att) return;
    const ok = await run(() => api(`/messages/threads/${id}/messages`, { body: { body, internal, attachment_id: att, client_id: newKey("m") } }));
    if (ok !== undefined) { setBody(""); setAtt(null); t.reload(); }
  };
  const suggest = async () => {
    const r = await run(() => api<{ text: string }>(`/messages/threads/${id}/suggest`));
    if (r) { setBody(r.text); toast("Suggested reply inserted – review and edit before sending", "info"); }
  };
  return (
    <div className="flex min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b px-4 py-2">
        <button className="text-xs text-brand-700 md:hidden" onClick={onBack}>← Back</button>
        <div className="text-sm font-semibold">{t.data?.subject}</div>{t.data?.ro && <Badge>{t.data.ro}</Badge>}{t.data?.customer && <span className="text-xs text-slate-500">{t.data.customer}</span>}
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto bg-slate-50 p-4">
        {!t.data ? <Loading /> : t.data.messages.length === 0 ? <p className="text-center text-sm text-slate-500">Say hello 👋</p> : t.data.messages.map((m) => (
          <div key={m.id} className={cx("flex", m.mine ? "justify-end" : "justify-start")}>
            <div className={cx("max-w-[78%] rounded-2xl px-3 py-2 text-sm shadow-sm", m.internal ? "border border-dashed border-amber-400 bg-amber-50" : m.mine ? "bg-brand-600 text-white" : "bg-white")}>
              {!m.mine && <div className="text-[11px] font-medium opacity-70">{m.sender}</div>}
              {m.internal && <div className="text-[10px] font-semibold text-amber-700">Internal note – not visible to customer</div>}
              {m.attachment_id && <div className="my-1"><PhotoThumb id={m.attachment_id} size={120} /></div>}
              {m.body && <div className="whitespace-pre-wrap">{m.body}</div>}
              <div className={cx("mt-0.5 text-[10px]", m.mine && !m.internal ? "text-brand-100" : "text-slate-400")}>{m.time_label}{m.mine ? ` · ${m.delivery}` : ""}</div>
            </div>
          </div>
        ))}
        <div ref={end} />
      </div>
      <div className="space-y-2 border-t p-3">
        <p className="text-[11px] text-slate-400">Chat doesn&apos;t approve work or change bookings – use the Approvals and Appointments pages for that.</p>
        <Textarea rows={2} value={body} onChange={(e) => setBody(e.target.value)} placeholder="Type a message…" onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); } }} />
        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex cursor-pointer items-center gap-1 rounded-lg border px-2 py-1.5 text-xs text-slate-600 hover:bg-slate-50">
            <ImagePlus className="h-4 w-4" />{att ? "Photo attached" : "Photo"}
            <input type="file" accept="image/jpeg,image/png,image/webp" className="hidden" onChange={async (e) => { const f = e.target.files?.[0]; if (f) setAtt(await uploadPhoto(f)); }} />
          </label>
          {role === "manager" && <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={internal} onChange={(e) => setInternal(e.target.checked)} />Internal note</label>}
          {role === "manager" && <Button size="sm" variant="ghost" onClick={suggest}><Sparkles className="h-3.5 w-3.5" />Suggest reply</Button>}
          <Button size="sm" className="ml-auto" busy={busy} onClick={send}><Send className="h-3.5 w-3.5" />Send</Button>
        </div>
      </div>
    </div>
  );
}
