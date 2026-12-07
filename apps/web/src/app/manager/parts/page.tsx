"use client";
import { PartsRequests, StockTable } from "@/components/PartsDesk";
import { PageHeader } from "@/components/ui";
export default function Page() {
  return <div className="space-y-4"><PageHeader title="Parts" sub="Readiness of today's work, alternative sourcing and stock" /><PartsRequests /><StockTable /></div>;
}
