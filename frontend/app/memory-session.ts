"use client";

import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { VoCareApiError, vocareApi, type ApiMemoryMoment, type ApiSession } from "./vocare-api";
import type { MemoryImageStatus, MemoryMoment, MemoryMomentDraft } from "./memory-data";

export type MemoryMomentsSession = {
  memories: MemoryMoment[];
  currentIndex: number;
  setCurrentIndex: Dispatch<SetStateAction<number>>;
  loading: boolean;
  error: string;
  mutating: boolean;
  refresh: () => Promise<void>;
  ensureImage: (id: number) => Promise<boolean>;
  addMemory: (draft: MemoryMomentDraft, file: File) => Promise<void>;
  updateMemory: (id: number, draft: MemoryMomentDraft) => Promise<void>;
  /** An unsaved AI draft of what the photo shows; the person reads and saves it with updateMemory. */
  describeMemory: (id: number) => Promise<string>;
  deleteMemory: (id: number) => Promise<void>;
};

const MAX_CONCURRENT_IMAGE_REQUESTS = 3;
const loadErrorMessage = "暫時無法載入回憶，請稍後再試。";
const permissionErrorMessage = "你沒有權限查看這個回憶相簿。";

function mapMemory(memory: ApiMemoryMoment, imageUrl: string | null = null, imageStatus: MemoryImageStatus = "idle"): MemoryMoment {
  return {
    id: memory.id,
    imageUrl,
    imageStatus,
    imageWidth: memory.image_width,
    imageHeight: memory.image_height,
    altText: memory.title,
    title: memory.title,
    description: memory.description,
    visualDescription: memory.visual_description ?? "",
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
  const [memories, setMemoriesState] = useState<MemoryMoment[]>([]);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [mutating, setMutating] = useState(false);
  const generation = useRef(0);
  const mounted = useRef(true);
  const mutationInFlight = useRef(false);
  const refreshInFlight = useRef<Promise<void> | null>(null);
  const sessionRef = useRef(session);
  const memoriesRef = useRef<MemoryMoment[]>([]);
  const recordsRef = useRef(new Map<number, ApiMemoryMoment>());
  const objectUrls = useRef(new Set<string>());
  const imageRequests = useRef(new Map<number, Promise<boolean>>());
  const imageRequestKeys = useRef(new Map<number, symbol>());
  const activeImageRequests = useRef(0);
  const imageWaiters = useRef<Array<() => void>>([]);
  const albumIdentity = `${session.role}:${session.profileId}:${seniorId}`;

  useEffect(() => {
    sessionRef.current = session;
  }, [session]);

  const setMemories = useCallback((updater: SetStateAction<MemoryMoment[]>) => {
    const next = typeof updater === "function"
      ? (updater as (value: MemoryMoment[]) => MemoryMoment[])(memoriesRef.current)
      : updater;
    memoriesRef.current = next;
    setMemoriesState(next);
  }, []);

  const revoke = useCallback((url: string | null) => {
    if (url && objectUrls.current.delete(url)) URL.revokeObjectURL(url);
  }, []);

  const revokeAll = useCallback(() => {
    objectUrls.current.forEach(url => URL.revokeObjectURL(url));
    objectUrls.current.clear();
  }, []);

  const acquireImageSlot = useCallback(() => new Promise<void>(resolve => {
    const start = () => {
      activeImageRequests.current += 1;
      resolve();
    };
    if (activeImageRequests.current < MAX_CONCURRENT_IMAGE_REQUESTS) start();
    else imageWaiters.current.push(start);
  }), []);

  const releaseImageSlot = useCallback(() => {
    activeImageRequests.current = Math.max(0, activeImageRequests.current - 1);
    imageWaiters.current.shift()?.();
  }, []);

  const ensureImage = useCallback((id: number) => {
    const current = memoriesRef.current.find(memory => memory.id === id);
    if (!current) return Promise.resolve(false);
    if (current.imageStatus === "loaded") return Promise.resolve(true);
    const existing = imageRequests.current.get(id);
    if (existing) return existing;

    const requestGeneration = generation.current;
    const requestKey = Symbol();
    setMemories(previous => previous.map(memory => memory.id === id
      ? { ...memory, imageStatus: "loading" }
      : memory));

    const request = (async () => {
      let acquired = false;
      try {
        await acquireImageSlot();
        acquired = true;
        if (!mounted.current || requestGeneration !== generation.current || !recordsRef.current.has(id)) return false;
        const blob = await vocareApi.fetchMemoryMomentImage(sessionRef.current, id);
        const imageUrl = URL.createObjectURL(blob);
        if (!mounted.current || requestGeneration !== generation.current || !recordsRef.current.has(id)) {
          URL.revokeObjectURL(imageUrl);
          return false;
        }
        const previousUrl = memoriesRef.current.find(memory => memory.id === id)?.imageUrl ?? null;
        if (previousUrl && previousUrl !== imageUrl) revoke(previousUrl);
        objectUrls.current.add(imageUrl);
        setMemories(previous => previous.map(memory => memory.id === id
          ? { ...memory, imageUrl, imageStatus: "loaded" }
          : memory));
        return true;
      } catch {
        if (mounted.current && requestGeneration === generation.current && recordsRef.current.has(id)) {
          setMemories(previous => previous.map(memory => memory.id === id
            ? { ...memory, imageStatus: "error" }
            : memory));
        }
        return false;
      } finally {
        if (acquired) releaseImageSlot();
        if (imageRequestKeys.current.get(id) === requestKey) {
          imageRequests.current.delete(id);
          imageRequestKeys.current.delete(id);
        }
      }
    })();
    imageRequests.current.set(id, request);
    imageRequestKeys.current.set(id, requestKey);
    return request;
  }, [acquireImageSlot, releaseImageSlot, revoke, setMemories]);

  const refresh = useCallback(() => {
    if (refreshInFlight.current) return refreshInFlight.current;
    const requestGeneration = generation.current;
    const request = (async () => {
      setLoading(true);
      setError("");
      try {
        const records = await vocareApi.listMemoryMoments(sessionRef.current, seniorId);
        if (!mounted.current || requestGeneration !== generation.current) return;

        const nextRecordIds = new Set(records.map(record => record.id));
        memoriesRef.current.forEach(memory => {
          if (!nextRecordIds.has(memory.id)) revoke(memory.imageUrl);
        });
        recordsRef.current = new Map(records.map(record => [record.id, record]));
        const existingById = new Map(memoriesRef.current.map(memory => [memory.id, memory]));
        const next = records.map(record => {
          const existing = existingById.get(record.id);
          if (!existing) return mapMemory(record);
          return mapMemory(
            record,
            existing.imageUrl,
            existing.imageStatus === "error" ? "idle" : existing.imageStatus,
          );
        });
        setMemories(next);
        setCurrentIndex(index => Math.min(index, Math.max(0, next.length - 1)));
      } catch (failure) {
        if (!mounted.current || requestGeneration !== generation.current) return;
        revokeAll();
        recordsRef.current.clear();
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
  }, [revoke, revokeAll, seniorId, setMemories]);

  useEffect(() => {
    mounted.current = true;
    const requestsForAlbum = imageRequests.current;
    const requestKeysForAlbum = imageRequestKeys.current;
    const effectGeneration = ++generation.current;
    queueMicrotask(() => {
      if (!mounted.current || effectGeneration !== generation.current) return;
      revokeAll();
      recordsRef.current.clear();
      imageRequests.current.clear();
      imageRequestKeys.current.clear();
      setMemories([]);
      setCurrentIndex(0);
      void refresh();
    });
    return () => {
      mounted.current = false;
      generation.current += 1;
      refreshInFlight.current = null;
      recordsRef.current.clear();
      requestsForAlbum.clear();
      requestKeysForAlbum.clear();
      revokeAll();
    };
  }, [albumIdentity, refresh, revokeAll, setMemories]);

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
      if (!mounted.current || requestGeneration !== generation.current) return;
      recordsRef.current.set(ready.id, ready);
      const added = mapMemory(ready);
      const next = [...memoriesRef.current, added].sort(compareBackendOrder);
      setMemories(next);
      setCurrentIndex(next.findIndex(memory => memory.id === ready.id));
      setError("");
      if (!await ensureImage(ready.id)) await ensureImage(ready.id);
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [ensureImage, loading, seniorId, setMemories]);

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
        ...(draft.visualDescription === undefined ? {} : { visual_description: draft.visualDescription }),
      });
      if (!mounted.current || requestGeneration !== generation.current) return;
      recordsRef.current.set(id, updated);
      setMemories(previous => previous.map(memory => memory.id === id
        ? { ...memory, title: updated.title, altText: updated.title, description: updated.description, visualDescription: updated.visual_description ?? "", memoryDate: updated.memory_date, updatedAt: updated.updated_at }
        : memory).sort(compareBackendOrder));
      setError("");
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [loading, setMemories]);

  const describeMemory = useCallback(async (id: number) => {
    const result = await vocareApi.describeMemoryMoment(sessionRef.current, id);
    return result.description;
  }, []);

  const deleteMemory = useCallback(async (id: number) => {
    if (loading || refreshInFlight.current) throw new Error("回憶相簿正在載入中");
    if (mutationInFlight.current) throw new Error("回憶正在儲存中");
    mutationInFlight.current = true;
    setMutating(true);
    const requestGeneration = generation.current;
    try {
      await vocareApi.deleteMemoryMoment(sessionRef.current, id);
      if (!mounted.current || requestGeneration !== generation.current) return;
      recordsRef.current.delete(id);
      const removed = memoriesRef.current.find(memory => memory.id === id);
      if (removed) revoke(removed.imageUrl);
      const next = memoriesRef.current.filter(memory => memory.id !== id);
      setMemories(next);
      setCurrentIndex(index => Math.min(index, Math.max(0, next.length - 1)));
      setError("");
    } finally {
      if (mounted.current && requestGeneration === generation.current) setMutating(false);
      mutationInFlight.current = false;
    }
  }, [loading, revoke, setMemories]);

  return { memories, currentIndex, setCurrentIndex, loading, error, mutating, refresh, ensureImage, addMemory, updateMemory, describeMemory, deleteMemory };
}
