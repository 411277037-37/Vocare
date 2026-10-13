"use client";

import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { DEMO_MEMORY_MOMENTS, type MemoryMoment } from "./memory-data";

export type MemoryMomentsSession = {
  memories: MemoryMoment[];
  currentIndex: number;
  setCurrentIndex: Dispatch<SetStateAction<number>>;
  addMemory: (memory: MemoryMoment, objectUrl: string) => void;
  updateMemory: (memory: MemoryMoment) => void;
  deleteMemory: (id: string) => void;
};

export function useMemoryMomentsSession(initialMemories: readonly MemoryMoment[] = DEMO_MEMORY_MOMENTS): MemoryMomentsSession {
  const [memories, setMemories] = useState<MemoryMoment[]>(() => initialMemories.map(memory => ({ ...memory })));
  const [currentIndex, setCurrentIndex] = useState(() => Math.min(2, Math.max(0, initialMemories.length - 1)));
  const objectUrls = useRef(new Set<string>());

  useEffect(() => {
    const ownedUrls = objectUrls.current;
    return () => {
      ownedUrls.forEach(url => URL.revokeObjectURL(url));
      ownedUrls.clear();
    };
  }, []);

  const addMemory = useCallback((memory: MemoryMoment, objectUrl: string) => {
    objectUrls.current.add(objectUrl);
    const next = [...memories, memory];
    setMemories(next);
    setCurrentIndex(next.length - 1);
  }, [memories]);

  const updateMemory = useCallback((updated: MemoryMoment) => {
    setMemories(previous => previous.map(memory => memory.id === updated.id ? updated : memory));
  }, []);

  const deleteMemory = useCallback((id: string) => {
    const removed = memories.find(memory => memory.id === id);
    if (removed?.temporary && objectUrls.current.delete(removed.imageUrl)) URL.revokeObjectURL(removed.imageUrl);
    const next = memories.filter(memory => memory.id !== id);
    setMemories(next);
    setCurrentIndex(index => Math.min(index, Math.max(0, next.length - 1)));
  }, [memories]);

  return { memories, currentIndex, setCurrentIndex, addMemory, updateMemory, deleteMemory };
}
