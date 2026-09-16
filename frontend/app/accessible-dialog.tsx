"use client";

import { useEffect, useRef, type ComponentProps } from "react";

/** Shared keyboard behavior for the existing dialogs; never confirms an action. */
export function AccessibleDialog({ onDismiss, children, ...props }: ComponentProps<"section"> & { onDismiss?: () => void }) {
  const root = useRef<HTMLElement>(null);
  const dismiss = useRef(onDismiss);
  useEffect(() => { dismiss.current = onDismiss; }, [onDismiss]);
  useEffect(() => {
    const dialog = root.current!;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const background: { element: HTMLElement; inert: boolean }[] = [];
    for (let branch: HTMLElement | null = dialog; branch?.parentElement; branch = branch.parentElement) {
      for (const sibling of Array.from(branch.parentElement.children)) {
        if (sibling !== branch && sibling instanceof HTMLElement && !["SCRIPT", "STYLE"].includes(sibling.tagName)) {
          background.push({ element: sibling, inert: sibling.inert });
          sibling.inert = true;
        }
      }
    }
    const controls = () => Array.from(dialog.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex="0"]')).filter(element => !element.hidden && element.getClientRects().length > 0);
    const focusFirst = () => (controls()[0] ?? dialog).focus();
    focusFirst();
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        dismiss.current?.();
      }
      if (event.key === "Tab") {
        const elements = controls();
        const first = elements[0] ?? dialog;
        const last = elements.at(-1) ?? dialog;
        if (!dialog.contains(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
        else if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && (document.activeElement === last || document.activeElement === dialog)) { event.preventDefault(); first.focus(); }
      }
    };
    const contain = (event: FocusEvent) => {
      if (event.target instanceof Node && !dialog.contains(event.target)) focusFirst();
    };
    // A saving button can become disabled and send focus to body. Escape/Tab
    // must still work while the modal owns the document.
    document.addEventListener("keydown", keydown);
    document.addEventListener("focusin", contain);
    return () => {
      document.removeEventListener("keydown", keydown);
      document.removeEventListener("focusin", contain);
      for (const { element, inert } of background) element.inert = inert;
      if (previous?.isConnected) previous.focus();
    };
  }, []);
  return <section {...props} ref={root} role="dialog" aria-modal="true" tabIndex={-1}>{children}</section>;
}
