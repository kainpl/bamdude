/**
 * The app's one hover hint: an element's `data-hint` shows in the themed hint
 * after a resting pointer or on keyboard focus, never also as the browser's
 * `title`; a press, Esc, the pointer leaving or the element leaving the page
 * hides it, and its text follows the element's.
 */
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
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
});
