import { NextResponse } from "next/server";
export const dynamic = "force-dynamic";
/** Runtime (not build-time) API location, so ports can be changed via environment without rebuilding. */
export function GET() {
  return NextResponse.json({ apiUrl: process.env.PUBLIC_API_URL || process.env.NEXT_PUBLIC_API_URL || "" });
}
