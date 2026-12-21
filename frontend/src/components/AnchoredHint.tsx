import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/** Kept clear between the hint and the viewport edge. */
const VIEWPORT_MARGIN = 8;
/** Between the hint and its anchor. */
const ANCHOR_GAP = 6;
/** From the pointer's tip down past the cursor's own picture, as the browser places a `title`. */
const BELOW_POINTER = 20;

export type HintPoint = { x: number; y: number };

/**
 * The themed hint {@link HintLayer} shows for an element's `data-hint`, in place
 * of the browser's `title`. It is rendered into `document.body`, so a modal's
 * edge or a scroll box's `overflow` never cuts it: centred under its anchor,
 * above it when there is no room below, and pulled back inside the viewport
 * sideways. Given the pointer's `point`, it is centred on the pointer instead,
 * below the cursor (above when there is no room) – a wide row's middle can be
 * far from where one points. Long text wraps; a line break in the text is kept.
 */
export function AnchoredHint({ anchor, text, point = null }: { anchor: HTMLElement | null; text: string; point?: HintPoint | null }) {
  const hint = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);

  const place = useCallback(() => {
    if (!anchor || !hint.current) return;
    const width = hint.current.offsetWidth;
    const height = hint.current.offsetHeight;
    const viewportWidth = document.documentElement.clientWidth;
    let centre: number;
    let below: number;
    let above: number;
    if (point) {
      centre = point.x;
      below = point.y + BELOW_POINTER;
      above = point.y - ANCHOR_GAP - height;
    } else {
      const box = anchor.getBoundingClientRect();
      centre = box.left + box.width / 2;
      below = box.bottom + ANCHOR_GAP;
      above = box.top - ANCHOR_GAP - height;
    }
    const left = Math.max(VIEWPORT_MARGIN, Math.min(centre - width / 2, viewportWidth - width - VIEWPORT_MARGIN));
    const top = below + height > window.innerHeight - VIEWPORT_MARGIN ? above : below;
    setPosition({ left, top });
  }, [anchor, point]);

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
      className="pointer-events-none z-[1000] max-w-[min(20rem,calc(100vw-16px))] whitespace-pre-line break-words px-2 py-0.5 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-xs shadow-lg text-white"
    >
      {text}
    </div>,
    document.body,
  );
}
