"use client";

import { useEffect, useRef, useState } from "react";

export function useCanvasSize() {
  const ref = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ x: 0, y: 0, dpr: 1 });
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => {
      const bounds = element.getBoundingClientRect();
      const next = { x: bounds.width, y: bounds.height, dpr: Math.min(window.devicePixelRatio || 1, 2) };
      setSize(previous => previous.x === next.x && previous.y === next.y && previous.dpr === next.dpr ? previous : next);
    };
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(element);
    window.addEventListener("resize", measure);
    measure();
    return () => { observer?.disconnect(); window.removeEventListener("resize", measure); };
  }, []);
  return { ref, size };
}
