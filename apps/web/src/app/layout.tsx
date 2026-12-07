import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "BaySync · Appointment & Dispatch Orchestrator", description: "Intelligent technician dispatch and same-day disruption recovery for dealership service teams" };
export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#455230" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-IN">
      <body>{children}</body>
    </html>
  );
}
