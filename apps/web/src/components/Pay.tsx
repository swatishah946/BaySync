"use client";
import { Badge } from "./ui";

export interface InvoiceV {
  id: number; number: string | null; status: string; payment_status: string; ro_id: number; ro: string; ro_status: string; collected: boolean; customer: { name: string }; vehicle: { make: string; model: string; registration: string };
  issued_at: string | null; tax_rate_bp: number; subtotal_paise: number; discount_paise: number; tax_paise: number; total_paise: number; credited_paise: number; paid_paise: number; refunded_paise: number; balance_paise: number;
  items: { id: number; category: string; description: string; qty: number; unit_price_paise: number; discount_paise: number; tax_paise: number; line_total_paise: number }[];
  payments: { id: number; kind: string; method: string; amount_paise: number; status: string; reference: string; reason: string | null; at: string }[];
  credit_notes: { number: string; category: string; total_paise: number; reason: string; at: string }[]; void_reason: string | null;
}

export function PayBadge({ s }: { s: string }) {
  const tone = { paid: "green", partially_paid: "amber", unpaid: "rose", refunded: "violet", draft: "slate", void: "slate" }[s] || "slate";
  return <Badge tone={tone}>{s.replace("_", " ")}</Badge>;
}

