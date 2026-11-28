"use client";

import type { LoginSession } from "./auth-session";
import type { MemoryMoment } from "./memory-data";
import { MemoryMoments } from "./memory-moments";
import { useMemoryMomentsSession } from "./memory-session";

export function MemoryMomentsPage({ session, seniorId, onChat }: {
  session: LoginSession;
  seniorId: number;
  onChat?: (memory: MemoryMoment) => void;
}) {
  const memorySession = useMemoryMomentsSession(session, seniorId);
  return <MemoryMoments
    seniorId={seniorId}
    viewerName={session.name}
    viewerRole={session.role}
    viewerAccountId={session.accountId}
    memorySession={memorySession}
    onChat={onChat}
  />;
}
