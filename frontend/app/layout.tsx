import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import "./elderly-visual-dashboard.css";
import "./health-settings.css";
import "./daily-checkin.css";
import "./family-messaging.css";
import "./profile-avatar.css";
import "./family-contact-settings.css";
import "./memory-moments.css";
import "./device-management.css";
import "./elderly-shell.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  referrer: "no-referrer",
  title: "VoCare｜長者智慧陪伴與照護",
  description: "結合 AI 陪伴、健康感知、安全確認與家屬協作的長者智慧照護介面。",
  other: {
    "codex-preview": "development",
  },
  icons: {
    icon: "/favicon.svg",
    shortcut: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-Hant">
      <body
        className={`${geistSans.variable} ${geistMono.variable} antialiased`}
      >
        {children}
      </body>
    </html>
  );
}
