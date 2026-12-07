"use client";
import { PartsRequests } from "@/components/PartsDesk";
import { PageHeader } from "@/components/ui";
export default function Page() {
  return <div className="space-y-4"><PageHeader title="Part requests" sub="Reserve, issue, record delays and receipts. Every delay or receipt automatically triggers impact analysis for the manager." /><PartsRequests /></div>;
}
