import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ModelMesh — AI Inference Control Plane",
  description:
    "Multi-tenant AI inference gateway with cost/latency/balanced routing, circuit breakers, Redis rate limits, and exact USD budgets.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-zinc-950 text-zinc-100 antialiased selection:bg-emerald-500/30">
        {children}
      </body>
    </html>
  );
}
