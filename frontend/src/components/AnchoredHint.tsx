import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/** Kept clear between the hint and the viewport edge. */
const VIEWPORT_MARGIN = 8;
/** Between the hint and its anchor. */
const ANCHOR_GAP = 6;

/**
 * A themed hover hint for a small control — the one hint it shows, in place of
 * the browser's `title`. It is rendered into `document.body`, so a modal's edge
 * or a scroll box's `overflow` never cuts it: centred under its anchor, above it
 * when there is no room below, and pulled back inside the viewport sideways.
 * The caller mounts it while the anchor is hovered or focused and gives the
 * anchor the same text as its `aria-label`.
 */
export function AnchoredHint({ anchor, text }: { anchor: HTMLElement | null; text: string }) {
  const hint = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);

  const place = useCallback(() => {
    if (!anchor || !hint.current) return;
    const box = anchor.getBoundingClientRect();
    const width = hint.current.offsetWidth;
    const height = hint.current.offsetHeight;
    const viewportWidth = document.documentElement.clientWidth;
    const left = Math.max(VIEWPORT_MARGIN, Math.min(box.left + box.width / 2 - width / 2, viewportWidth - width - VIEWPORT_MARGIN));
    const below = box.bottom + ANCHOR_GAP;
    const top = below + height > window.innerHeight - VIEWPORT_MARGIN ? box.top - ANCHOR_GAP - height : below;
    setPosition({ left, top });
  }, [anchor]);

  useLayoutEffect(place, [place, text]);
  useEffect(() => {
    // `capture`: a modal scrolls in its own box, and a listener on window alone never hears it.
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => { window.removeEventListener('scroll', place, true); window.removeEventListener('resize', place); };
  }, [place]);

  return createPortal(
    <div
      ref={hint}
      role="tooltip"
      style={{ position: 'fixed', left: position?.left ?? 0, top: position?.top ?? 0, visibility: position ? 'visible' : 'hidden' }}
      className="pointer-events-none z-[1000] px-2 py-0.5 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-xs whitespace-nowrap shadow-lg text-white"
    >
      {text}
    </div>,
    document.body,
  );
}
