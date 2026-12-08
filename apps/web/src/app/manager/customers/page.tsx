"use client";
import { KeyRound, Search } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Empty, Field, Input, Loading, Modal, PageHeader, Stat } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

interface CustomerRow {
  id: number; name: string; phone: string | null; email: string | null;
  has_login: boolean; login_email: string | null; visits: number; last_visit: string | null;
  vehicles: { id: number; label: string; vin: string; mileage: number }[];
}

export default function CustomersPage() {
  const [q, setQ] = useState("");
  const list = useApi<CustomerRow[]>(`/manager/customers?limit=500&q=${encodeURIComponent(q.trim())}`, ["customer.", "appointment.", "ro."]);
  const [grant, setGrant] = useState<CustomerRow | null>(null);
  const rows = list.data ?? [];
  const withLogin = rows.filter((c) => c.has_login).length;
  return (
    <div className="space-y-4">
      <PageHeader title="Customers" sub="Everyone who has booked online or been added at the desk: contact details, cars, visits and app access." />
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Customers" value={rows.length} />
        <Stat label="Can sign in to the app" value={withLogin} tone="teal" />
        <Stat label="Desk-only (no login)" value={rows.length - withLogin} tone={rows.length - withLogin ? "amber" : "slate"} />
        <Stat label="Vehicles on file" value={rows.reduce((n, c) => n + c.vehicles.length, 0)} />
      </div>
      <Card pad={false} title={
        <div className="relative w-full max-w-sm">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, phone, email or car" className="pl-8" />
        </div>}>
        {!list.data ? <Loading /> : rows.length === 0 ? (
          <div className="p-4"><Empty title={q ? "No customer matches that search" : "No customers yet"}
            body="Customers appear here when they create an account or when the desk records a walk-in." /></div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-sm">
              <thead className="bg-slate-50 text-left text-xs text-slate-500">
                <tr><th className="px-3 py-2">Customer</th><th>Contact</th><th>Vehicles</th><th>Visits</th><th>App access</th><th></th></tr>
              </thead>
              <tbody>{rows.map((c) => (
                <tr key={c.id} className="border-t align-top">
                  <td className="px-3 py-2 font-medium">{c.name}</td>
                  <td className="py-2 text-xs">{c.phone ?? "—"}<div className="text-slate-500">{c.email ?? "no email"}</div></td>
                  <td className="py-2 text-xs">{c.vehicles.length === 0 ? <span className="text-slate-400">—</span> :
                    c.vehicles.map((v) => <div key={v.id}>{v.label}<span className="text-slate-500"> · {v.mileage.toLocaleString()} km</span></div>)}</td>
                  <td className="py-2 text-xs">{c.visits}{c.last_visit && <div className="text-slate-500">last {c.last_visit}</div>}</td>
                  <td className="py-2 text-xs">{c.has_login ? <Badge tone="green">Signs in as {c.login_email}</Badge> : <Badge tone="amber">Desk only</Badge>}</td>
                  <td className="whitespace-nowrap px-3 py-2 text-right">{!c.has_login &&
                    <Button size="sm" variant="secondary" onClick={() => setGrant(c)}><KeyRound className="h-3.5 w-3.5" />Give app access</Button>}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Card>
      {grant && <AccessModal c={grant} onClose={() => setGrant(null)} onDone={() => { setGrant(null); list.reload(); }} />}
    </div>
  );
}

function AccessModal({ c, onClose, onDone }: { c: CustomerRow; onClose: () => void; onDone: () => void }) {
  const [email, setEmail] = useState(c.email ?? "");
  const [password, setPassword] = useState("");
  const { busy, run } = useAction();
  const save = () => run(() => api(`/manager/customers/${c.id}/account`, { body: { email, password } }), `${c.name} can now sign in`)
    .then((x) => x !== undefined && onDone());
  return (
    <Modal open onClose={onClose} title={`Give ${c.name} app access`}
      footer={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button busy={busy} onClick={save} disabled={!email || password.length < 8}>Create login</Button></>}>
      <p className="mb-3 text-sm text-slate-600">The customer signs in with this email and temporary password and sees their existing visits and cars right away. They can change it later from the account menu (Change password).</p>
      <Field label="Email"><Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
      <Field label="Temporary password" hint="At least 8 characters with a letter and a digit. Tell it to the customer in person.">
        <Input type="text" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" /></Field>
    </Modal>
  );
}
