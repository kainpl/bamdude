import { useEffect, type RefObject } from 'react';

/** What a person does to move the page themselves. */
const OWN_MOVES = ['wheel', 'touchmove', 'keydown', 'pointerdown'] as const;
/** Long enough for a slow first answer; after it a growing page no longer moves the reader. */
const HOLD_MS = 10_000;

/**
 * Brings the block an address names to the top, and keeps it there while the page around it still grows:
 * the print-state diagnostics are drawn at once, the printers' table over them a moment later, and a single
 * scroll would leave the reader in the middle of that table. The person's own move ends the hold.
 *
 * `targets` – ids from the most exact to the block itself; the first one on the page is taken.
 */
export function useAnchorScroll({ address, targets, container }: {
  /** Changes with every navigation, so the same anchor opened again scrolls again. */
  address: string;
  /** Empty – the address names no block of the open tab. */
  targets: string[];
  container: RefObject<HTMLElement | null>;
}): void {
  const wanted = targets.join(' ');

  useEffect(() => {
    if (!wanted) return;
    const place = () => {
      const target = wanted.split(' ').map((id) => document.getElementById(id)).find((el) => el !== null);
      target?.scrollIntoView?.({ block: 'start' });
    };
    place();
    const observer = new ResizeObserver(place);
    if (container.current) observer.observe(container.current);
    const release = () => {
      observer.disconnect();
      clearTimeout(timer);
      OWN_MOVES.forEach((name) => window.removeEventListener(name, release));
    };
    const timer = setTimeout(release, HOLD_MS);
    OWN_MOVES.forEach((name) => window.addEventListener(name, release, { passive: true }));
    return release;
  }, [address, wanted, container]);
}
