import type { Metadata } from "next";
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
import "./schedule-care.css";
import "./safety-center.css";
import "./family-telemetry.css";
import "./family-access-center.css";
import "./ui-sound-preference.css";
import "./reply-voice-preference.css";
import "./today-overview.css";
import "./today-care-panels.css";
import "./family-overview.css";
import "./companion-home.css";
import "./demo-video-call.css";
import "./family-snapshots.css";
import "./family-snapshot-camera.css";
import "./apple-health.css";
import "./family-care-analytics.css";
import "./family-alert-center.css";
import "./family-fall-detection.css";
import "./family-message-center.css";
import "./agent-memory-dialog.css";
import "./adaptive-insights.css";
import "./conversation-health-notes.css";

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
    <html lang="zh-Hant-TW">
      <body className="antialiased">{children}</body>
    </html>
  );
}
