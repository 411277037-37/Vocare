"use client";

import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { VoCareApiError, vocareApi, type ApiMemoryMoment, type ApiSession } from "./vocare-api";
import type { MemoryMoment, MemoryMomentDraft } from "./memory-data";

export type MemoryMomentsSession = {
  memories: MemoryMoment[];
  currentIndex: number;
  setCurrentIndex: Dispatch<SetStateAction<number>>;
  loading: boolean;
  error: string;
  mutating: boolean;
  refresh: () => Promise<void>;
  addMemory: (draft: MemoryMomentDraft, file: File) => Promise<void>;
  updateMemory: (id: number, draft: MemoryMomentDraft) => Promise<void>;
  deleteMemory: (id: number) => Promise<void>;
};

const loadErrorMessage = "暫時無法載入回憶，請稍後再試。";
const permissionErrorMessage = "你沒有權限查看這個回憶相簿。";

function mapMemory(memory: ApiMemoryMoment, imageUrl: string): MemoryMoment {
  return {
    id: memory.id,
    imageUrl,
    altText: memory.title,
    title: memory.title,
    description: memory.description,
    memoryDate: memory.memory_date,
    createdBy: memory.created_by_name,
    createdByRole: memory.created_by_role,
    createdByAccountId: memory.created_by_account_id,
    createdAt: memory.created_at,
    updatedAt: memory.updated_at,
  };
}

function compareBackendOrder(left: MemoryMoment, right: MemoryMoment) {
  return right.memoryDate.localeCompare(left.memoryDate)
    || right.createdAt.localeCompare(left.createdAt)
    || right.id - left.id;
}

export function useMemoryMomentsSession(session: ApiSession, seniorId: number): MemoryMomentsSession {
  const [memories, setMemories] = useState<MemoryMoment[]>([]);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [mutating, setMutating] = useState(false);
  const generation = useRef(0);
  const mounted = useRef(true);
  const mutationInFlight = useRef(false);
  const refreshInFlight = useRef<Promise<void> | null>(null);
  const sessionRef = useRef(session);
  const objectUrls = useRef(new Set<string>());
  const albumIdentity = `${session.role}:${session.profileId}:${seniorId}`;

  useEffect(() => {
    sessionRef.current = session;
  }, [session]);

  const revoke = useCallback((url: string) => {
    if (objectUrls.current.delete(url)) URL.revokeObjectURL(url);
  }, []);

  const revokeAll = useCallback(() => {
    objectUrls.current.forEach(url => URL.revokeObjectURL(url));
    objectUrls.current.clear();
  }, []);

  const loadImage = useCallback(async (memory: ApiMemoryMoment) => {
    const blob = await vocareApi.fetchMemoryMomentImage(sessionRef.current, memory.id);
    const imageUrl = URL.createObjectURL(blob);
    return { memory: mapMemory(memory, imageUrl), imageUrl };
  }, []);

  const refresh = useCallback(() => {
    if (refreshInFlight.current) return refreshInFlight.current;
    const requestGeneration = generation.current;
    const request = (async () => {
      setLoading(true);
      setError("");
      try {
        const records = await vocareApi.listMemoryMoments(sessionRef.current, seniorId);
        const loaded = await Promise.allSettled(records.map(loadImage));
        const successful = loaded.flatMap(result => result.status === "fulfilled" ? [result.value] : []);
        if (!mounted.current || requestGeneration !== generation.current) {
          successful.forEach(({ imageUrl }) => URL.revokeObjectURL(imageUrl));
          return;
        }
        const oldUrls = new Set(objectUrls.current);
        objectUrls.current = new Set(successful.map(({ imageUrl }) => imageUrl));
        setMemories(successful.map(({ memory }) => memory));
        setCurrentIndex(index => Math.min(index, Math.max(0, successful.length - 1)));
        oldUrls.forEach(url => URL.revokeObjectURL(url));
        const failedImages = loaded.length - successful.length;
        setError(failedImages ? `${failedImages} 張照片暫時無法載入，可稍後重新載入。` : "");
      } catch (failure) {
        if (!mounted.current || requestGeneration !== generation.current) return;
        revokeAll();
        setMemories([]);
        setCurrentIndex(0);
        setError(failure instanceof VoCareApiError && failure.status === 403 ? permissionErrorMessage : loadErrorMessage);
      } finally {
        if (mounted.current && requestGeneration === generation.current) setLoading(false);
      }
    })();
    refreshInFlight.current = request;
    void request.finally(() => {
      if (refreshInFlight.current === request) refreshInFlight.current = null;
    });
    return request;
  }, [loadImage, revokeAll, seniorId]);

  useEffect(() => {
    mounted.current = true;
    const effectGeneration = ++generation.current;
    queueMicrotask(() => {
      if (!mounted.current || effectGeneration !== generation.current) return;
      revokeAll();
      setMemories([]);
      setCurrentIndex(0);
      void refresh();
    });
    return () => {
      mounted.current = false;
      generation.current += 1;
      refreshInFlight.current = null;
      revokeAll();
    };
  }, [albumIdentity, refresh, revokeAll]);

  const addMemory = useCallback(async (draft: MemoryMomentDraft, file: File) => {
    if (loading || refreshInFlight.current) throw new Error("回憶相簿正在載入中");
    if (mutationInFlight.current) throw new Error("回憶正在儲存中");
    mutationInFlight.current = true;
    setMutating(true);
    const requestGeneration = generation.current;
    let created: ApiMemoryMoment | null = null;
    try {
      created = await vocareApi.createMemoryMoment(sessionRef.current, seniorId, {
        title: draft.title,
        description: draft.description,
        memory_date: draft.memoryDate,
      });
      let ready: ApiMemoryMoment;
      try {
        ready = await vocareApi.uploadMemoryMomentImage(sessionRef.current, created.id, file);
      } catch (uploadError) {
        try { await vocareApi.deleteMemoryMoment(sessionRef.current, created.id); } catch { /* Keep the original upload failure. */ }
        throw uploadError;
      }
      let loaded: { memory: MemoryMoment; imageUrl: string };
      try {
        loaded = await loadImage(ready);
      } catch {
        if (mounted.current && requestGeneration === generation.current) {
          await refresh();
        }
        return;
      }
      if (!mounted.current || requestGeneration !== generation.current) {
        URL.revokeObjectURL(loaded.imageUrl);
        return;
      }
      objectUrls.current.add(loaded.imageUrl);
      setMemories(previous => {
        const next = [...previous, loaded.memory].sort(compareBackendOrder);
        setCurrentIndex(next.findIndex(memory => memory.id === loaded.memory.id));
        return next;
      });
      setError("");
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [loadImage, loading, refresh, seniorId]);

  const updateMemory = useCallback(async (id: number, draft: MemoryMomentDraft) => {
    if (loading || refreshInFlight.current) throw new Error("回憶相簿正在載入中");
    if (mutationInFlight.current) throw new Error("回憶正在儲存中");
    mutationInFlight.current = true;
    setMutating(true);
    const requestGeneration = generation.current;
    try {
      const updated = await vocareApi.updateMemoryMoment(sessionRef.current, id, {
        title: draft.title,
        description: draft.description,
        memory_date: draft.memoryDate,
      });
      if (!mounted.current || requestGeneration !== generation.current) return;
      setMemories(previous => previous.map(memory => memory.id === id
        ? { ...memory, title: updated.title, altText: updated.title, description: updated.description, memoryDate: updated.memory_date, updatedAt: updated.updated_at }
        : memory).sort(compareBackendOrder));
      setError("");
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [loading]);

  const deleteMemory = useCallback(async (id: number) => {
    if (loading || refreshInFlight.current) throw new Error("回憶相簿正在載入中");
    if (mutationInFlight.current) throw new Error("回憶正在儲存中");
    mutationInFlight.current = true;
    setMutating(true);
    const requestGeneration = generation.current;
    try {
      await vocareApi.deleteMemoryMoment(sessionRef.current, id);
      if (!mounted.current || requestGeneration !== generation.current) return;
      setMemories(previous => {
        const removed = previous.find(memory => memory.id === id);
        if (removed) revoke(removed.imageUrl);
        const next = previous.filter(memory => memory.id !== id);
        setCurrentIndex(index => Math.min(index, Math.max(0, next.length - 1)));
        return next;
      });
      setError("");
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [loading, revoke]);

  return { memories, currentIndex, setCurrentIndex, loading, error, mutating, refresh, addMemory, updateMemory, deleteMemory };
}
