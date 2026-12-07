"use client";
import { Car, Plus } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Button, Card, Field, Input, Loading, Modal } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";

interface Veh { id: number; make: string; model: string; registration: string; vin: string; mileage: number }
function Inner() {
  const sp = useSearchParams();
  const v = useApi<Veh[]>("/customer/vehicles", []);
  const [open, setOpen] = useState(sp.get("new") === "1");
  const [f, setF] = useState({ make: "", model: "", registration: "", vin: "", mileage: "" });
  const { busy, run } = useAction();
  if (!v.data) return <Loading />;
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <div className="flex justify-end"><Button onClick={() => setOpen(true)}><Plus className="h-4 w-4" />Add vehicle</Button></div>
      <div className="grid gap-3 sm:grid-cols-2">{v.data.map((x) => (
        <Card key={x.id}><div className="flex items-center gap-3"><Car className="h-10 w-10 text-brand-600" /><div><div className="text-lg font-semibold">{x.make} {x.model}</div><div className="text-sm text-slate-600">{x.registration}</div><div className="text-xs text-slate-500">VIN {x.vin} · {x.mileage.toLocaleString("en-IN")} km</div></div></div></Card>
      ))}</div>
      <Modal open={open} onClose={() => setOpen(false)} title="Register a vehicle" footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button busy={busy} onClick={() => run(() => api("/customer/vehicles", { body: { ...f, mileage: Number(f.mileage || 0) } }), "Vehicle added").then((x) => { if (x) { setOpen(false); v.reload(); } })}>Save</Button></>}>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Make"><Input value={f.make} onChange={(e) => setF({ ...f, make: e.target.value })} placeholder="Hyundai" /></Field>
          <Field label="Model"><Input value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })} placeholder="Creta" /></Field>
          <Field label="Registration"><Input value={f.registration} onChange={(e) => setF({ ...f, registration: e.target.value })} placeholder="MH-02-AB-1234" /></Field>
          <Field label="Odometer (km)"><Input type="number" value={f.mileage} onChange={(e) => setF({ ...f, mileage: e.target.value })} /></Field>
          <div className="col-span-2"><Field label="VIN (11–17 characters)"><Input value={f.vin} onChange={(e) => setF({ ...f, vin: e.target.value })} /></Field></div>
        </div>
      </Modal>
    </div>
  );
}
export default function Page() { return <Suspense><Inner /></Suspense>; }
