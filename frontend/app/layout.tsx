import "./globals.css";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "USAPI Control Panel",
  description: "Universal Session-to-API Platform Dashboard",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
