"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api, setSession, SessionUser } from "@/lib/api";
import { Button, ErrorBox, Field, Input } from "@/components/ui";

export default function Register() {
  const router = useRouter();
  const [f, setF] = useState({ name: "", email: "", phone: "", password: "" });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await api<{ token: string; user: SessionUser }>("/auth/register", { body: f });
      setSession(r.token, r.user);
      router.replace("/customer/vehicles?new=1");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Registration failed");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex min-h-screen items-center justify-center bg-sand-100 p-4">
      <form onSubmit={submit} className="w-full max-w-md space-y-4 rounded-2xl border bg-white p-8 shadow-xl">
        <h1 className="text-xl font-semibold">Create your customer account</h1>
        <p className="text-sm text-slate-500">Staff accounts are created by your service manager.</p>
        {err && <ErrorBox error={err} />}
        <Field label="Full name"><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required minLength={2} /></Field>
        <Field label="Email"><Input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} required /></Field>
        <Field label="Mobile number"><Input value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} required minLength={6} /></Field>
        <Field label="Password" hint="At least 8 characters"><Input type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required minLength={8} /></Field>
        <Button type="submit" busy={busy} className="w-full">Create account</Button>
        <p className="text-center text-sm text-slate-500">Already registered? <Link href="/login?as=customer" className="text-brand-700 hover:underline">Sign in</Link></p>
      </form>
    </div>
  );
}
