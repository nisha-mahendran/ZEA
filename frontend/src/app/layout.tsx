import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ZEA / On-call control room",
  description: "Incident evidence and operational state from ZEA.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
