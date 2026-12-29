// What the Settings content shows right now, read from the DOM it rendered:
// which sections are drawn, which one the reader is looking at, where a jump
// should land, and the words a search should light up on the page.

import { useEffect, useState, type RefObject } from 'react';

const SECTION_SELECTOR = '[id^="card-"], [id^="page-"]';

function isDrawn(element: Element): boolean {
  return element.getClientRects().length > 0 || element.childElementCount > 0;
}

/**
 * The section ids drawn inside the content, kept current as cards come and go
 * (many wait for a query of their own). `version` moves on every change, for
 * effects that must retry when something new appears.
 */
export function useDrawnSections(container: RefObject<HTMLElement | null>) {
  const [state, setState] = useState<{ ids: Set<string>; version: number }>({ ids: new Set(), version: 0 });

  useEffect(() => {
    const root = container.current;
    if (!root) return;
    let frame = 0;
    const read = () => {
      frame = 0;
      const ids = new Set<string>();
      root.querySelectorAll(SECTION_SELECTOR).forEach((element) => {
        if (isDrawn(element)) ids.add(element.id);
      });
      setState((previous) => {
        const same = previous.ids.size === ids.size && [...ids].every((id) => previous.ids.has(id));
        return same ? { ids: previous.ids, version: previous.version + 1 } : { ids, version: previous.version + 1 };
      });
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(read);
    };
    read();
    const observer = new MutationObserver(schedule);
    observer.observe(root, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [container]);

  return state;
}

function appTop(): number {
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--app-top').trim();
  if (!raw) return 0;
  const value = parseFloat(raw);
  if (raw.endsWith('rem')) return value * parseFloat(getComputedStyle(document.documentElement).fontSize || '16');
  return Number.isFinite(value) ? value : 0;
}

/**
 * The section the reader is looking at: the last one whose top has passed the
 * line just under the header. At the very bottom of the page, the last one
 * on screen — a short last card never reaches the line.
 */
export function useScrollSpy(anchors: string[], version: number): string | null {
  const [active, setActive] = useState<string | null>(null);
  const key = anchors.join('|');

  useEffect(() => {
    const ids = key ? key.split('|') : [];
    if (!ids.length) {
      setActive(null);
      return;
    }
    let frame = 0;
    const read = () => {
      frame = 0;
      const line = appTop() + 96;
      const drawn = ids
        .map((id) => document.getElementById(id))
        .filter((element): element is HTMLElement => !!element && element.getClientRects().length > 0);
      if (!drawn.length) {
        setActive(null);
        return;
      }
      let current: HTMLElement | null = null;
      for (const element of drawn) {
        if (element.getBoundingClientRect().top <= line) current = element;
      }
      const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
      if (atBottom) {
        const onScreen = drawn.filter((element) => element.getBoundingClientRect().top < window.innerHeight);
        if (onScreen.length) current = onScreen[onScreen.length - 1];
      }
      setActive(current ? current.id : null);
    };
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(read);
    };
    read();
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    return () => {
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [key, version]);

  return active;
}

/** The first element inside `root` whose own text reads `text`, if any. */
export function findTextElement(root: HTMLElement, text: string): HTMLElement | null {
  const wanted = text.toLocaleLowerCase();
  const head = wanted.split('…')[0].trim();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let fallback: HTMLElement | null = null;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (!parent || parent.closest('script, style, option')) continue;
    const own = (parent.textContent ?? '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
    if (own === wanted || own.includes(wanted)) return parent;
    if (!fallback && head.length >= 8 && own.includes(head)) fallback = parent;
  }
  return fallback;
}

const HOLD_MS = 5000;
const READER_MOVES = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;

/**
 * Scrolls to an element and keeps it there while the page is still loading: a card above that
 * fills in late (a bot's chats) would push it out of sight. Ends by itself, or at the reader's
 * first move. Returns what ends it earlier.
 */
export function scrollAndHold(root: HTMLElement, element: HTMLElement, block: ScrollLogicalPosition): () => void {
  const scroll = () => element.scrollIntoView?.({ block });
  scroll();
  if (typeof ResizeObserver === 'undefined') return () => {};
  let ended = false;
  let height = root.offsetHeight;
  const observer = new ResizeObserver(() => {
    if (ended || !element.isConnected || root.offsetHeight === height) return;
    height = root.offsetHeight;
    scroll();
  });
  const end = () => {
    ended = true;
    observer.disconnect();
    clearTimeout(timer);
    READER_MOVES.forEach((name) => window.removeEventListener(name, end, true));
  };
  const timer = setTimeout(end, HOLD_MS);
  READER_MOVES.forEach((name) => window.addEventListener(name, end, { capture: true, passive: true }));
  observer.observe(root);
  return end;
}

/** Briefly marks an element the reader was sent to. */
export function flash(element: HTMLElement) {
  element.animate?.(
    [
      { backgroundColor: 'rgb(0 174 66 / 0.28)', borderRadius: '6px' },
      { backgroundColor: 'rgb(0 174 66 / 0)', borderRadius: '6px' },
    ],
    { duration: 1800, easing: 'ease-out' },
  );
}

/** The same for a whole card: a ring, for its own background would hide the other one. */
export function flashCard(element: HTMLElement) {
  element.animate?.(
    [
      { boxShadow: '0 0 0 3px rgb(0 174 66 / 0.9)', borderRadius: '12px' },
      { boxShadow: '0 0 0 3px rgb(0 174 66 / 0.9)', borderRadius: '12px', offset: 0.6 },
      { boxShadow: '0 0 0 3px rgb(0 174 66 / 0)', borderRadius: '12px' },
    ],
    { duration: 2200, easing: 'ease-out' },
  );
}

const HIGHLIGHT = 'settings-search';

/**
 * Lights up the searched words in the content, without touching the DOM React
 * owns (the CSS Custom Highlight API; a browser without it shows no marks).
 */
export function useInPageHighlight(container: RefObject<HTMLElement | null>, words: string[], version: number) {
  const key = words.join(' ');
  const registry = typeof CSS !== 'undefined' ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
  const HighlightCtor = (globalThis as unknown as { Highlight?: new (...ranges: Range[]) => unknown }).Highlight;
  const supported = !!registry && !!HighlightCtor;

  useEffect(() => {
    if (!supported) return;
    const root = container.current;
    const list = key ? key.split(' ') : [];
    if (!root || !list.length) {
      registry!.delete(HIGHLIGHT);
      return;
    }
    const ranges: Range[] = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node && ranges.length < 600; node = walker.nextNode()) {
      const parent = node.parentElement;
      if (!parent || parent.closest('script, style, textarea, option')) continue;
      const text = (node.nodeValue ?? '').toLocaleLowerCase();
      for (const word of list) {
        let from = 0;
        while (from <= text.length - word.length) {
          const at = text.indexOf(word, from);
          if (at < 0) break;
          const range = document.createRange();
          range.setStart(node, at);
          range.setEnd(node, at + word.length);
          ranges.push(range);
          from = at + word.length;
        }
      }
    }
    registry!.set(HIGHLIGHT, new HighlightCtor!(...ranges));
  }, [container, key, version, supported, registry, HighlightCtor]);

  useEffect(
    () => () => {
      registry?.delete(HIGHLIGHT);
    },
    [registry],
  );
}
