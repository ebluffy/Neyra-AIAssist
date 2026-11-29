'use client';

import { useEffect, type RefObject } from 'react';

/** Close an open <details> when the pointer lands outside it or Escape is pressed inside it. */
export function useDismissDetails(
  ref: RefObject<HTMLDetailsElement | null>,
  open: boolean,
  onClose: () => void,
) {
  useEffect(() => {
    if (!open) return;
    const close = () => {
      const element = ref.current;
      if (element?.open) element.open = false;
      onClose();
    };
    const onPointerDown = (event: PointerEvent) => {
      const element = ref.current;
      if (!element?.open) return;
      const target = event.target as Node | null;
      if (target && element.contains(target)) return;
      close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      const element = ref.current;
      if (!element?.open) return;
      // Esc belongs to the focused layer: ignore it when focus is elsewhere
      // or a modal is above this popover.
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      if (!element.contains(document.activeElement)) return;
      event.preventDefault();
      event.stopPropagation();
      close();
      element.querySelector('summary')?.focus();
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [ref, open, onClose]);
}
