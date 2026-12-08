/**
 * The app's pictures from the server, asked a few at a time and only on screen (owner, 2026-12-04).
 *
 * A page of a few hundred thumbnails asked them all at once; on a small server (a NAS) the pictures'
 * authority check ran late, the pictures failed with 503 and the WebSocket closed. A picture is now
 * asked when it comes near the screen, at most `MAX_ACTIVE_PICTURES` at a time, in the order they
 * came; one that leaves the screen before its turn leaves the queue, and a page that closes stops
 * the pictures it was still loading.
 */
import { StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { setMediaToken, withMediaToken } from '../../api/client';
import { QueuedImg } from '../../components/QueuedImg';
import { MAX_ACTIVE_PICTURES, PICTURE_SLOT_MS, resetImageQueueForTests } from '../../utils/imageQueue';

class FakeIntersectionObserver {
  static all: FakeIntersectionObserver[] = [];
  /** Report every observed element on screen at once, inside `observe`. */
  static reportAtOnce = false;
  readonly targets = new Set<Element>();
  readonly callback: IntersectionObserverCallback;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeIntersectionObserver.all.push(this);
  }
  observe(target: Element) {
    this.targets.add(target);
    if (FakeIntersectionObserver.reportAtOnce) {
      const entry = { target, isIntersecting: true } as IntersectionObserverEntry;
      this.callback([entry], this as unknown as IntersectionObserver);
    }
  }
  unobserve(target: Element) {
    this.targets.delete(target);
  }
  disconnect() {
    this.targets.clear();
  }
}

/** Bring *elements* on screen (or take them off). */
function onScreen(elements: Element[], visible = true) {
  act(() => {
    for (const observer of FakeIntersectionObserver.all) {
      const entries = elements
        .filter((el) => observer.targets.has(el))
        .map((target) => ({ target, isIntersecting: visible }) as IntersectionObserverEntry);
      if (entries.length) observer.callback(entries, observer as unknown as IntersectionObserver);
    }
  });
}

/** Thumbnails as the app's pages render them: the address through `withMediaToken` — bare while
 *  no media token has arrived, which *bare* forces. */
function List({ ids, firstVersion, bare }: { ids: number[]; firstVersion?: number; bare?: boolean }) {
  return (
    <>
      {ids.map((id, index) => {
        const url = `/api/v1/archives/${id}/thumbnail${index === 0 && firstVersion ? `?v=${firstVersion}` : ''}`;
        return <QueuedImg key={id} data-testid={`pic-${id}`} src={bare ? url : withMediaToken(url)} alt="" />;
      })}
    </>
  );
}

const pictures = (ids: number[]) => ids.map((id) => screen.getByTestId(`pic-${id}`) as HTMLImageElement);
const asked = (images: HTMLImageElement[]) => images.filter((img) => img.hasAttribute('src')).length;

beforeEach(() => {
  FakeIntersectionObserver.all = [];
  FakeIntersectionObserver.reportAtOnce = false;
  vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver);
  resetImageQueueForTests();
  setMediaToken('t');
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  resetImageQueueForTests();
  setMediaToken(null);
});

const IDS = Array.from({ length: MAX_ACTIVE_PICTURES + 2 }, (_, i) => i + 1);

describe('QueuedImg', () => {
  it('asks for no picture until it comes near the screen', () => {
    render(<List ids={[1]} />);
    const [img] = pictures([1]);
    expect(img.hasAttribute('src')).toBe(false);
    onScreen([img]);
    expect(img.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
  });

  it('asks a few at a time, and the next when one loads or fails', () => {
    render(<List ids={IDS} />);
    const images = pictures(IDS);
    onScreen(images);
    expect(asked(images)).toBe(MAX_ACTIVE_PICTURES);
    expect(images[MAX_ACTIVE_PICTURES].hasAttribute('src')).toBe(false);

    fireEvent.load(images[0]);
    expect(images[MAX_ACTIVE_PICTURES].hasAttribute('src')).toBe(true);
    fireEvent.error(images[1]);
    expect(images[MAX_ACTIVE_PICTURES + 1].hasAttribute('src')).toBe(true);
  });

  it('takes a picture that left the screen before its turn out of the queue', () => {
    render(<List ids={IDS} />);
    const images = pictures(IDS);
    onScreen(images);
    onScreen([images[MAX_ACTIVE_PICTURES]], false);

    fireEvent.load(images[0]);

    expect(images[MAX_ACTIVE_PICTURES].hasAttribute('src')).toBe(false);
    expect(images[MAX_ACTIVE_PICTURES + 1].hasAttribute('src')).toBe(true);
  });

  it('stops the pictures of a page that closed and gives their turns to the next page', () => {
    const first = render(<List ids={IDS} />);
    const loading = pictures(IDS).slice(0, MAX_ACTIVE_PICTURES);
    onScreen(pictures(IDS));
    first.unmount();
    for (const img of loading) expect(img.hasAttribute('src')).toBe(false);

    const next = [101, 102, 103, 104].slice(0, MAX_ACTIVE_PICTURES);
    render(<List ids={next} />);
    const images = pictures(next);
    onScreen(images);
    expect(asked(images)).toBe(next.length);
  });

  it('frees the turn of a picture that never answers', () => {
    vi.useFakeTimers();
    render(<List ids={IDS} />);
    const images = pictures(IDS);
    onScreen(images);
    expect(images[MAX_ACTIVE_PICTURES].hasAttribute('src')).toBe(false);

    act(() => vi.advanceTimersByTime(PICTURE_SLOT_MS));

    expect(images[MAX_ACTIVE_PICTURES].hasAttribute('src')).toBe(true);
  });

  it('keeps the picture on screen while a new version waits for its turn', () => {
    const view = render(<List ids={IDS} />);
    const images = pictures(IDS);
    onScreen(images);
    fireEvent.load(images[0]);
    // The queue is full again; the first picture gets a new address.
    view.rerender(<List ids={IDS} firstVersion={2} />);
    const [first] = pictures([1]);
    expect(first).toBe(images[0]);
    onScreen([first]);
    expect(first.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
    // Its turn comes after the picture that was waiting before it.
    fireEvent.load(images[1]);
    expect(first.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
    fireEvent.load(images[2]);
    expect(first.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?v=2&token=t');
  });

  it('keeps its turn through StrictMode’s rehearsal of an unmount – the element never left the page', () => {
    FakeIntersectionObserver.reportAtOnce = true;
    render(
      <StrictMode>
        <List ids={IDS} />
      </StrictMode>,
    );
    const images = pictures(IDS);
    expect(asked(images)).toBe(MAX_ACTIVE_PICTURES);
  });

  it('waits for the media token before it asks a picture rendered without one', () => {
    setMediaToken(null);
    FakeIntersectionObserver.reportAtOnce = true; // as a browser does when an element is observed
    render(<List ids={[1]} bare />);
    const [img] = pictures([1]);
    // Asked now, it would be refused (401) and asked again, outside the queue, when the token came.
    expect(img.hasAttribute('src')).toBe(false);

    act(() => setMediaToken('t'));

    expect(img.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
  });

  it('keeps a picture asked with the token when its page renders the same address with it', () => {
    const view = render(<List ids={IDS} bare />);
    const images = pictures(IDS);
    onScreen(images);
    fireEvent.load(images[0]);
    expect(images[0].getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
    FakeIntersectionObserver.reportAtOnce = true; // a picture watched again is reported on screen at once
    // The page re-renders and wraps its addresses now; the pictures are not queued again: the next
    // picture's turn still comes from the next load, and the first keeps the address it loaded with.
    view.rerender(<List ids={IDS} />);
    fireEvent.load(images[1]);
    expect(images[MAX_ACTIVE_PICTURES + 1].hasAttribute('src')).toBe(true);
    expect(images[0].getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
  });

  it('does not ask a loaded picture again when the token is refreshed', () => {
    render(<List ids={[1]} bare />);
    const [img] = pictures([1]);
    onScreen([img]);
    fireEvent.load(img);

    act(() => setMediaToken('t2'));

    expect(img.getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
  });

  it('shows a picture at once where the browser cannot tell what is on screen', () => {
    vi.unstubAllGlobals();
    vi.stubGlobal('IntersectionObserver', undefined);
    render(<List ids={[1]} />);
    expect(pictures([1])[0].getAttribute('src')).toBe('/api/v1/archives/1/thumbnail?token=t');
  });
});
