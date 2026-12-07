"use client";
import { useEffect, useState } from "react";
import { Button, Card, Field, Input, Loading } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

export default function Profile() {
  const p = useApi<{ name: string; phone: string; email: string }>("/customer/profile", []);
  const [f, setF] = useState({ name: "", phone: "" });
  const { busy, run } = useAction();
  useEffect(() => { if (p.data) setF({ name: p.data.name, phone: p.data.phone ?? "" }); }, [p.data]);
  if (!p.data) return <Loading />;
  return (
    <div className="mx-auto max-w-md"><Card title="Profile"><div className="space-y-3">
      <Field label="Email (login)"><Input value={p.data.email} disabled /></Field>
      <Field label="Name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Mobile"><Input value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} /></Field>
      <Button busy={busy} onClick={() => run(() => api("/customer/profile", { method: "PATCH", body: f }), "Saved")}>Save</Button>
    </div></Card></div>
  );
}
