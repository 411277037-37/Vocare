"use client";

import type { LoginSession } from "./auth-session";
import { MemoryMoments } from "./memory-moments";
import { useMemoryMomentsSession } from "./memory-session";

export function MemoryMomentsPage({ session, seniorId }: {
  session: LoginSession;
  seniorId: number;
}) {
  const memorySession = useMemoryMomentsSession(session, seniorId);
  return <MemoryMoments
    seniorId={seniorId}
    viewerName={session.name}
    viewerRole={session.role}
    viewerAccountId={session.accountId}
    memorySession={memorySession}
  />;
}
