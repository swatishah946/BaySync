"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { api, homeFor, Role, setSession, SessionUser } from "@/lib/api";
import { Button, ErrorBox, Field, Input } from "@/components/ui";


function LoginInner() {
  const router = useRouter();
  const sp = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState<string | null>(sp.get("expired") ? "Your session expired. Please sign in again." : null);
  const [busy, setBusy] = useState(false);

  const submit = async (e?: React.FormEvent, em = email, pw = password) => {
    e?.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await api<{ token: string; user: SessionUser }>("/auth/login", { body: { email: em, password: pw } });
      setSession(r.token, r.user);
      const next = sp.get("next");
      router.replace(next && next.startsWith(`/${r.user.role === "technician" ? "tech" : r.user.role}`) ? next : homeFor(r.user.role as Role));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Sign in failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-sand-100 p-4">
      <div className={`grid w-full overflow-hidden rounded-2xl border bg-white shadow-xl max-w-md`}>
        <form onSubmit={submit} className="space-y-4 p-8">
          <Link href="/" className="flex items-center gap-2">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-brand-600 font-bold text-white">BS</div>
            <span className="font-semibold">BaySync</span>
          </Link>
          <div>
            <h1 className="text-xl font-semibold text-slate-900">Sign in</h1>
            <p className="text-sm text-slate-500">Staff are routed to their portal by their server-assigned role.</p>
          </div>
          {err && <ErrorBox error={err} />}
          <Field label="Email"><Input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></Field>
          <Field label="Password"><Input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></Field>
          <Button type="submit" busy={busy} className="w-full">Sign in</Button>
          <p className="text-center text-sm text-slate-500">New customer? <Link href="/register" className="font-medium text-brand-700 hover:underline">Create an account</Link></p>
        </form>

      </div>
    </div>
  );
}

export default function LoginPage() {
  return <Suspense><LoginInner /></Suspense>;
}
