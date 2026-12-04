/**
 * One queue for the app's pictures from the server (owner, 2026-12-04), used through `QueuedImg`.
 *
 * A page of a few hundred thumbnails asked them all at once. On a small server (a NAS) the check of
 * the pictures' authority then ran late: they failed with 503, and the WebSocket closed with them.
 * So a picture is asked only when it comes near the screen, at most `MAX_ACTIVE_PICTURES` at a time,
 * in the order they came; a picture that leaves the screen before its turn leaves the queue, and a
 * picture whose page closes gives its turn back (its component also stops the load).
 */

/** Pictures loading at once — under the browser's six connections to one server, so the page's own
 *  requests are not stuck behind its pictures. */
export const MAX_ACTIVE_PICTURES = 4;

/** A turn held this long by a picture that neither loaded nor failed is given to the next one. */
export const PICTURE_SLOT_MS = 15_000;

/** How far off the screen a picture is already asked, so a scroll finds it ready. */
const NEAR_SCREEN = '200px';

export interface PictureTurn {
  /** Give the turn back — loaded, failed, gone, or no longer wanted. Repeat calls do nothing. */
  release(): void;
}

interface Entry {
  turn: PictureTurn;
  start: (turn: PictureTurn) => void;
  state: 'waiting' | 'active' | 'done';
  generation: number;
  timer?: ReturnType<typeof setTimeout>;
}

let active = 0;
let waiting: Entry[] = [];
let generation = 0;
let enabled = true;

function pump() {
  while (active < MAX_ACTIVE_PICTURES && waiting.length > 0) {
    const entry = waiting.shift()!;
    entry.state = 'active';
    active += 1;
    entry.timer = setTimeout(() => finish(entry), PICTURE_SLOT_MS);
    entry.start(entry.turn);
  }
}

function finish(entry: Entry) {
  if (entry.generation !== generation) return; // a turn from before a reset
  if (entry.state === 'active') {
    clearTimeout(entry.timer);
    active -= 1;
  } else if (entry.state === 'waiting') {
    waiting = waiting.filter((other) => other !== entry);
  }
  entry.state = 'done';
  pump();
}

/** Wait for a turn; *start* runs with it when it comes — at once, before this returns, when one is free. */
export function requestPictureTurn(start: (turn: PictureTurn) => void): PictureTurn {
  const entry = { start, state: 'waiting', generation } as Entry;
  entry.turn = { release: () => finish(entry) };
  waiting.push(entry);
  pump();
  return entry.turn;
}

/** Whether pictures go through the queue: the browser can tell what is on screen (without it they are
 *  asked at once, as before), and the queue is not switched off for tests. */
export function canWatchScreen(): boolean {
  return enabled && typeof IntersectionObserver !== 'undefined';
}

let observer: IntersectionObserver | null = null;
const watchers = new Map<Element, (near: boolean) => void>();

/** Call *onChange* whenever *el* comes near the screen or leaves it; returns the stop. */
export function watchNearScreen(el: Element, onChange: (near: boolean) => void): () => void {
  if (observer === null) {
    observer = new IntersectionObserver(
      (entries) => entries.forEach((entry) => watchers.get(entry.target)?.(entry.isIntersecting)),
      { rootMargin: NEAR_SCREEN },
    );
  }
  const own = observer;
  watchers.set(el, onChange);
  own.observe(el);
  return () => {
    if (watchers.get(el) === onChange) watchers.delete(el);
    own.unobserve(el);
  };
}

/** Every picture asked at once, as a plain `<img>`: the test DOM draws nothing and loads no picture, so
 *  nothing would come on screen and no turn would come back. The queue's own test switches it on again. */
export function disablePictureQueueForTests() {
  enabled = false;
}

/** A clean queue and observer for the next test, switched on. */
export function resetImageQueueForTests() {
  generation += 1;
  enabled = true;
  waiting = [];
  active = 0;
  observer?.disconnect();
  observer = null;
  watchers.clear();
}
