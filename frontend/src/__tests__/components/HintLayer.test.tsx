/**
 * The app's one hover hint: an element's `data-hint` shows in the themed hint
 * after a resting pointer or on keyboard focus, never also as the browser's
 * `title`; a press, Esc, the pointer leaving or the element leaving the page
 * hides it, and its text follows the element's. A pointer's hint sits by the
 * pointer and moves with it (a wide row's centre is far from where one points);
 * a keyboard's sits under its element.
 */
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { act, screen, waitFor } from '@testing-library/react';
import { render } from '../utils';

function Toggle() {
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(true);
  return (
    <div>
      {shown && <button type="button" data-hint={open ? 'Collapse' : 'Expand'} onClick={() => setOpen((v) => !v)}>toggle</button>}
      <button type="button" onClick={() => setShown(false)}>remove</button>
      <span data-hint={'First line\nSecond line'}>two lines</span>
      <span>no hint</span>
    </div>
  );
}

describe('hint layer', () => {
  it('shows a resting pointer’s hint and hides it when the pointer leaves', async () => {
    const user = userEvent.setup();
    render(<Toggle />);
    await user.hover(screen.getByText('two lines'));
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('First line Second line');
    expect(screen.getAllByRole('tooltip')).toHaveLength(1);
    await user.hover(screen.getByText('no hint'));
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });

  it('hides on a press and on Esc', async () => {
    const user = userEvent.setup();
    render(<Toggle />);
    await user.hover(screen.getByText('two lines'));
    await screen.findByRole('tooltip');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('tooltip')).toBeNull();
    await user.hover(screen.getByText('toggle'));
    await screen.findByRole('tooltip');
    await user.click(screen.getByText('toggle'));
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('follows the element’s text and goes with the element', async () => {
    const user = userEvent.setup();
    render(<Toggle />);
    const toggle = screen.getByText('toggle');
    await user.hover(toggle);
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Expand');
    act(() => { toggle.setAttribute('data-hint', 'Collapse'); });
    await waitFor(() => expect(screen.getByRole('tooltip')).toHaveTextContent('Collapse'));
    act(() => { toggle.remove(); });
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });

  it('shows at once on keyboard focus', async () => {
    const user = userEvent.setup();
    render(<Toggle />);
    await user.tab();
    expect(screen.getByText('toggle')).toHaveFocus();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Expand');
    await user.tab();
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });

  describe('where it shows', () => {
    // jsdom lays nothing out: a 1600 × 900 viewport, a hint 100 × 20, a row 1600 wide.
    const ROW = { left: 0, right: 1600, width: 1600, top: 100, bottom: 140, height: 40, x: 0, y: 100, toJSON: () => ({}) };
    function layOut() {
      vi.spyOn(document.documentElement, 'clientWidth', 'get').mockReturnValue(1600);
      vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(900);
      vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100);
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(20);
    }
    afterEach(() => { vi.restoreAllMocks(); });
    const point = (type: string, target: Element, x: number, y: number) =>
      act(() => { target.dispatchEvent(new MouseEvent(type, { bubbles: true, clientX: x, clientY: y })); });

    it('puts a pointer’s hint by the pointer and moves it with the pointer', async () => {
      layOut();
      render(<button type="button" data-hint="View archive">row</button>);
      const row = screen.getByText('row');
      vi.spyOn(row, 'getBoundingClientRect').mockReturnValue(ROW as DOMRect);
      point('pointerover', row, 1200, 120);
      const hint = await screen.findByRole('tooltip');
      // Centred on the pointer, below the cursor – not under the middle of the row (750, 146).
      await waitFor(() => expect([hint.style.left, hint.style.top]).toEqual(['1150px', '140px']));
      point('pointermove', row, 300, 125);
      await waitFor(() => expect([hint.style.left, hint.style.top]).toEqual(['250px', '145px']));
    });

    it('puts a pointer’s hint above the pointer when there is no room below', async () => {
      layOut();
      render(<button type="button" data-hint="View archive">row</button>);
      const row = screen.getByText('row');
      point('pointerover', row, 400, 885);
      const hint = await screen.findByRole('tooltip');
      await waitFor(() => expect([hint.style.left, hint.style.top]).toEqual(['350px', '859px']));
    });

    it('opens where the pointer rests, not where it came in', async () => {
      layOut();
      render(<button type="button" data-hint="View archive">row</button>);
      const row = screen.getByText('row');
      point('pointerover', row, 1200, 120);
      point('pointermove', row, 500, 130);
      const hint = await screen.findByRole('tooltip');
      await waitFor(() => expect([hint.style.left, hint.style.top]).toEqual(['450px', '150px']));
    });

    it('goes away when the page scrolls under a pointer’s hint', async () => {
      // The rows slide under a resting pointer: the hint would go on naming the row it opened on.
      layOut();
      render(<div><div data-testid="log" /><button type="button" data-hint="View archive">row</button></div>);
      point('pointerover', screen.getByText('row'), 1200, 120);
      await screen.findByRole('tooltip');
      // A box scrolling elsewhere moves nothing under the pointer.
      act(() => { screen.getByTestId('log').dispatchEvent(new Event('scroll')); });
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(screen.getByRole('tooltip')).toBeInTheDocument();
      act(() => { document.dispatchEvent(new Event('scroll')); });
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    });

    it('keeps a keyboard’s hint under its element', async () => {
      layOut();
      const user = userEvent.setup();
      render(<button type="button" data-hint="View archive">row</button>);
      vi.spyOn(screen.getByText('row'), 'getBoundingClientRect').mockReturnValue(ROW as DOMRect);
      await user.tab();
      const hint = await screen.findByRole('tooltip');
      await waitFor(() => expect([hint.style.left, hint.style.top]).toEqual(['750px', '146px']));
      // A pointer passing by neither moves it nor hides it.
      point('pointermove', document.body, 300, 125);
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
      expect([hint.style.left, hint.style.top]).toEqual(['750px', '146px']);
    });
  });
});
