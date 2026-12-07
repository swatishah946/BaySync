"use client";
import { StockTable } from "@/components/PartsDesk";
import { PageHeader } from "@/components/ui";
export default function Page() {
  return <div className="space-y-4"><PageHeader title="Stock & deliveries" sub="Transactional stock: reservations can never exceed on-hand quantity." /><StockTable /></div>;
}
