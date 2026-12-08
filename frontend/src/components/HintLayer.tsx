import { useEffect, useState } from 'react';
import { AnchoredHint } from './AnchoredHint';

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
 * resting pointer (mouse or pen, not touch) or a keyboard focus; a press, Esc,
 * the pointer leaving or the element leaving the page hides it. Mounted once at
 * the root. A `data-hint` names nothing to assistive technology: an icon-only
 * control keeps its `aria-label`.
 */
export function HintLayer() {
  const [hint, setHint] = useState<{ anchor: HTMLElement; text: string } | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    // The element under the pointer (or focus) the hint belongs to, shown or pending.
    let current: HTMLElement | null = null;
    let watch: MutationObserver | null = null;
    // A press focuses what it pressed; that focus is the pointer's, not the keyboard's.
    let pressing = false;

    const hide = () => {
      window.clearTimeout(timer);
      watch?.disconnect();
      watch = null;
      setHint(null);
    };
    const open = (anchor: HTMLElement) => {
      const text = anchor.dataset.hint;
      if (!text || !anchor.isConnected) return;
      watch?.disconnect();
      // The text follows the element's own (a toggle names its next state); a
      // removed element takes its hint with it.
      watch = new MutationObserver(() => {
        const next = anchor.dataset.hint;
        if (!anchor.isConnected || !next) { current = null; hide(); return; }
        setHint(old => (old && old.text === next ? old : { anchor, text: next }));
      });
      watch.observe(anchor, { attributes: true, attributeFilter: ['data-hint'] });
      watch.observe(document.body, { childList: true, subtree: true });
      setHint({ anchor, text });
    };
    const begin = (anchor: HTMLElement | null, delay: number) => {
      if (anchor === current) return;
      hide();
      current = anchor;
      if (anchor) timer = window.setTimeout(() => open(anchor), delay);
    };

    const over = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return;
      begin(hintAnchor(event.target), HOVER_DELAY_MS);
    };
    const out = (event: PointerEvent) => {
      if (!event.relatedTarget) { current = null; hide(); }
    };
    // After a press the hint stays away until the pointer moves to another element.
    const press = () => { pressing = true; hide(); };
    const release = () => { window.setTimeout(() => { pressing = false; }, 0); };
    const focus = (event: FocusEvent) => {
      const anchor = hintAnchor(event.target);
      if (anchor && !pressing && keyboardFocus(anchor)) { begin(null, 0); current = anchor; open(anchor); }
    };
    const blur = (event: FocusEvent) => {
      if (hintAnchor(event.target) === current) { current = null; hide(); }
    };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') hide(); };

    document.addEventListener('pointerover', over);
    document.addEventListener('pointerout', out);
    document.addEventListener('pointerdown', press, true);
    document.addEventListener('pointerup', release, true);
    document.addEventListener('pointercancel', release, true);
    document.addEventListener('focusin', focus);
    document.addEventListener('focusout', blur);
    document.addEventListener('keydown', key);
    return () => {
      hide();
      document.removeEventListener('pointerover', over);
      document.removeEventListener('pointerout', out);
      document.removeEventListener('pointerdown', press, true);
      document.removeEventListener('pointerup', release, true);
      document.removeEventListener('pointercancel', release, true);
      document.removeEventListener('focusin', focus);
      document.removeEventListener('focusout', blur);
      document.removeEventListener('keydown', key);
    };
  }, []);

  return hint ? <AnchoredHint anchor={hint.anchor} text={hint.text} /> : null;
}
