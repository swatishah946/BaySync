"use client";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Chat } from "@/components/Chat";
function Inner() { const sp = useSearchParams(); return <Chat role="customer" initialRo={sp.get("ro") ? Number(sp.get("ro")) : null} />; }
export default function Page() { return <Suspense><Inner /></Suspense>; }
