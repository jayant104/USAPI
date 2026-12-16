import "./globals.css";
import type { Metadata } from "next";
import VerificationAutoPopup from "./components/VerificationAutoPopup";

export const metadata: Metadata = {
  title: "USAPI Control Panel",
  description: "Universal Session-to-API Platform Dashboard",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        {children}
        <VerificationAutoPopup />
      </body>
    </html>
  );
}
