/**
 * A tall dialog fits the part of the screen the person can see (upstream #3664).
 *
 * The on-screen keyboard of a phone shrinks only `visualViewport`, not the layout
 * viewport `position: fixed` boxes are laid out in, so the overlay follows it: the
 * panel is bounded by the overlay and its body scrolls down to the footer above the
 * keyboard. Without the API the overlay keeps `inset-0`.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, screen } from '@testing-library/react';
import { render } from '../utils';
import { Modal } from '../../components/Modal';
import { _resetForTests } from '../../components/modalStack';

class FakeViewport extends EventTarget {
  offsetTop = 0;
  height = 800;
  move(offsetTop: number, height: number, type: 'resize' | 'scroll' = 'resize') {
    this.offsetTop = offsetTop;
    this.height = height;
    this.dispatchEvent(new Event(type));
  }
}

function overlayOf(dialog: HTMLElement) {
  return dialog.parentElement as HTMLElement;
}

afterEach(() => {
  cleanup();
  _resetForTests();
  vi.unstubAllGlobals();
});

describe('Modal and the visible viewport', () => {
  it('lays the overlay over the visible area and follows it when the keyboard opens', () => {
    const viewport = new FakeViewport();
    vi.stubGlobal('visualViewport', viewport);
    render(
      <Modal onClose={vi.fn()} title="Edit" footer={<button type="button">Save</button>}>
        <input aria-label="Name" />
      </Modal>,
    );
    const overlay = overlayOf(screen.getByRole('dialog'));
    expect(overlay.style.top).toBe('0px');
    expect(overlay.style.height).toBe('800px');
    expect(overlay.style.bottom).toBe('auto');

    act(() => viewport.move(0, 420)); // the keyboard takes the lower half
    expect(overlay.style.height).toBe('420px');

    act(() => viewport.move(120, 420, 'scroll')); // the page scrolled under the zoomed view
    expect(overlay.style.top).toBe('120px');
  });

  it('stops following the viewport once closed', () => {
    const viewport = new FakeViewport();
    const remove = vi.spyOn(viewport, 'removeEventListener');
    vi.stubGlobal('visualViewport', viewport);
    const { unmount } = render(
      <Modal onClose={vi.fn()} title="Edit">
        x
      </Modal>,
    );
    unmount();
    expect(remove.mock.calls.map(([type]) => type).sort()).toEqual(['resize', 'scroll']);
  });

  it('keeps inset-0 where the browser has no visualViewport', () => {
    vi.stubGlobal('visualViewport', undefined);
    render(
      <Modal onClose={vi.fn()} title="Edit">
        x
      </Modal>,
    );
    const overlay = overlayOf(screen.getByRole('dialog'));
    expect(overlay).toHaveClass('fixed', 'inset-0');
    expect(overlay.style.height).toBe('');
  });

  it('scrolls the body inside the panel without carrying the swipe to the page', () => {
    render(
      <Modal onClose={vi.fn()} title="Edit">
        <p>body</p>
      </Modal>,
    );
    const body = screen.getByText('body').parentElement as HTMLElement;
    expect(body).toHaveClass('min-h-0', 'flex-1', 'overflow-y-auto', 'overscroll-contain');
  });
});
