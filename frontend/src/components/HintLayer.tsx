import { useEffect, useState } from 'react';
import { AnchoredHint, type HintPoint } from './AnchoredHint';

/** As the browser's own `title`: a hint shows after the pointer rests, not as it passes. */
const HOVER_DELAY_MS = 300;

function hintAnchor(node: EventTarget | null): HTMLElement | null {
  return node instanceof Element ? node.closest<HTMLElement>('[data-hint]') : null;
}

function keyboardFocus(element: HTMLElement): boolean {
  try { return element.matches(':focus-visible'); } catch { return false; }
}

/**
 * The app's one hover hint, in place of the browser's `title`: any element with
 * `data-hint="…"` shows that text in the themed {@link AnchoredHint} — after a
 * resting pointer (mouse or pen, not touch), by the pointer and moving with it
 * while it stays on the element, or on a keyboard focus, under the element; a press, Esc,
 * the pointer leaving or the element leaving the page hides it. Mounted once at
 * the root. A `data-hint` names nothing to assistive technology: an icon-only
 * control keeps its `aria-label`.
 */
export function HintLayer() {
  const [hint, setHint] = useState<{ anchor: HTMLElement; text: string; point: HintPoint | null } | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    // The element under the pointer (or focus) the hint belongs to, shown or pending.
    let current: HTMLElement | null = null;
    let watch: MutationObserver | null = null;
    // A press focuses what it pressed; that focus is the pointer's, not the keyboard's.
    let pressing = false;
    // Where the pointer last was, and a pending move of a shown hint (one per frame).
    let pointer: HintPoint | null = null;
    let frame: number | undefined;
    // Whether the hint shown (or pending) is the pointer's, which a scroll takes away.
    let byPointer = false;

    const hide = () => {
      window.clearTimeout(timer);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      frame = undefined;
      watch?.disconnect();
      watch = null;
      setHint(null);
    };
    const open = (anchor: HTMLElement, point: HintPoint | null) => {
      const text = anchor.dataset.hint;
      if (!text || !anchor.isConnected) return;
      watch?.disconnect();
      // The text follows the element's own (a toggle names its next state); a
      // removed element takes its hint with it.
      watch = new MutationObserver(() => {
        const next = anchor.dataset.hint;
        if (!anchor.isConnected || !next) { current = null; hide(); return; }
        setHint(old => (old && old.text === next ? old : { anchor, text: next, point: old?.point ?? point }));
      });
      watch.observe(anchor, { attributes: true, attributeFilter: ['data-hint'] });
      watch.observe(document.body, { childList: true, subtree: true });
      setHint({ anchor, text, point });
    };
    const begin = (anchor: HTMLElement | null, delay: number) => {
      if (anchor === current) return;
      hide();
      current = anchor;
      byPointer = delay > 0;
      // A pointer's hint opens where the pointer rests by then.
      if (anchor) timer = window.setTimeout(() => open(anchor, pointer), delay);
    };

    const over = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return;
      pointer = { x: event.clientX, y: event.clientY };
      begin(hintAnchor(event.target), HOVER_DELAY_MS);
    };
    const move = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return;
      pointer = { x: event.clientX, y: event.clientY };
      if (frame !== undefined) return;
      frame = window.requestAnimationFrame(() => {
        frame = undefined;
        const at = pointer;
        // Only a pointer's hint moves; a keyboard's stays under its element.
        setHint(old => (old && old.point && at ? { ...old, point: at } : old));
      });
    };
    const out = (event: PointerEvent) => {
      if (!event.relatedTarget) { current = null; hide(); }
    };
    // After a press the hint stays away until the pointer moves to another element.
    const press = () => { pressing = true; hide(); };
    const release = () => { window.setTimeout(() => { pressing = false; }, 0); };
    const focus = (event: FocusEvent) => {
      const anchor = hintAnchor(event.target);
      if (anchor && !pressing && keyboardFocus(anchor)) { begin(null, 0); current = anchor; open(anchor, null); }
    };
    const blur = (event: FocusEvent) => {
      if (hintAnchor(event.target) === current) { current = null; hide(); }
    };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') hide(); };
    // The page scrolling under a resting pointer brings another element beneath it; the hint
    // would go on naming the one it opened on. Like a press, it stays away until the pointer
    // moves to another element. A keyboard's hint follows its element instead (AnchoredHint);
    // a box scrolling elsewhere (a live log) moves nothing under the pointer.
    const scroll = (event: Event) => {
      const box = event.target;
      if (!byPointer || !current) return;
      if (box === document || box === window || (box instanceof Node && box.contains(current))) hide();
    };

    document.addEventListener('pointerover', over);
    document.addEventListener('pointerout', out);
    document.addEventListener('pointermove', move, { passive: true });
    document.addEventListener('pointerdown', press, true);
    document.addEventListener('pointerup', release, true);
    document.addEventListener('pointercancel', release, true);
    document.addEventListener('focusin', focus);
    document.addEventListener('focusout', blur);
    document.addEventListener('keydown', key);
    // `capture`: a scroll box's scroll does not bubble.
    window.addEventListener('scroll', scroll, true);
    return () => {
      hide();
      document.removeEventListener('pointerover', over);
      document.removeEventListener('pointerout', out);
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerdown', press, true);
      document.removeEventListener('pointerup', release, true);
      document.removeEventListener('pointercancel', release, true);
      document.removeEventListener('focusin', focus);
      document.removeEventListener('focusout', blur);
      document.removeEventListener('keydown', key);
      window.removeEventListener('scroll', scroll, true);
    };
  }, []);

  return hint ? <AnchoredHint anchor={hint.anchor} text={hint.text} point={hint.point} /> : null;
}
