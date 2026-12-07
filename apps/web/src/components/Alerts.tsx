"use client";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { Badge, Button, Card, Empty, Loading, cx } from "./ui";

interface Notif { id: number; title: string; body: string; read: boolean; requires_ack: boolean; acked: boolean; at: string; type: string }

export function AlertsList({ title = "Alerts" }: { title?: string }) {
  const n = useApi<{ items: Notif[]; unread: number }>("/notifications?limit=100", ["*"]);
  if (!n.data) return <Loading />;
  const act = async (x: Notif) => { await api(`/notifications/${x.id}/${x.requires_ack ? "ack" : "read"}`, { method: "POST" }); n.reload(); };
  return (
    <Card title={<span className="flex items-center gap-2">{title}{n.data.unread > 0 && <Badge tone="rose">{n.data.unread} unread</Badge>}</span>}
      actions={<Button size="sm" variant="ghost" onClick={async () => { await api("/notifications/read-all", { method: "POST" }); n.reload(); }}>Mark all read</Button>}>
      {n.data.items.length === 0 ? <Empty title="You're all caught up" /> : (
        <ul className="space-y-2">
          {n.data.items.map((x) => (
            <li key={x.id} className={cx("rounded-lg border p-3 text-sm", !x.read ? "border-brand-200 bg-brand-50/50" : "bg-white", x.requires_ack && !x.acked && "border-amber-300 bg-amber-50")}>
              <div className="flex items-start justify-between gap-2"><span className="font-medium">{x.title}</span><span className="shrink-0 text-[11px] text-slate-400">{x.at}</span></div>
              <div className="mt-0.5 whitespace-pre-line text-xs text-slate-600">{x.body}</div>
              {(x.requires_ack && !x.acked) ? <Button size="sm" className="mt-2" onClick={() => act(x)}>Acknowledge</Button> : !x.read ? <Button size="sm" variant="ghost" className="mt-1" onClick={() => act(x)}>Mark read</Button> : x.acked ? <div className="mt-1 text-[11px] text-emerald-700">Acknowledged</div> : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
