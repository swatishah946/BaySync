"use client";
import { CalendarClock } from "lucide-react";
import Link from "next/link";
import { useApi } from "@/lib/hooks";
import type { OfferV } from "./OfferPanel";

/** Customer home: open date-change offers, each one tap away from Accept / Decline / Another time. */
export function CustomerOffers() {
  const o = useApi<OfferV[]>("/customer/offers", ["offer.", "notification."]);
  const open = (o.data ?? []).filter((x) => x.status === "offered" || x.status === "held");
  if (!open.length) return null;
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {open.map((x) => (
        <Link key={x.id} href={`/customer/offers/${x.id}`} className="flex items-center gap-3 rounded-xl border border-brand-300 bg-brand-50 p-4 hover:shadow">
          <CalendarClock className="h-6 w-6 text-brand-600" />
          <div><div className="font-semibold text-brand-900">New time offered for your {x.vehicle}</div>
            <div className="text-sm text-brand-800">{x.date_label}, {x.start_label} · please answer by {x.expires_label}</div></div>
        </Link>
      ))}
    </div>
  );
}
