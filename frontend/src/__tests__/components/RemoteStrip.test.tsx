import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { RemoteStrip } from '../../components/RemoteStrip';
import { render } from '../utils';

const remote = vi.hoisted(() => ({ now: null as object | null }));
vi.mock('../../hooks/useRemote', () => ({ useRemote: () => remote.now }));

const WEEK = 604_800;
const till = (seconds_left: number | null, until: string | null = '2027-02-01T10:00:00') => {
  remote.now = { groups: {}, until, seconds_left, may_close: false };
};

beforeEach(() => localStorage.removeItem('bamdude_remote_strip_closed'));

it('says nothing at home, without an end, or while the end is far', () => {
  for (const set of [() => { remote.now = null; }, () => till(null, null), () => till(WEEK + 1)]) {
    set();
    const { unmount } = render(<RemoteStrip />);
    expect(screen.queryByRole('status')).toBeNull();
    unmount();
  }
});

it('a closed strip stays closed until the next step', async () => {
  till(WEEK);
  const first = render(<RemoteStrip />);
  expect(screen.getByRole('status')).toHaveTextContent(/The access from afar ends .*2027/);
  await userEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(screen.queryByRole('status')).toBeNull();
  first.unmount();

  for (const [left, shown] of [[90_000, false], [86_400, true]] as const) {
    till(left);
    const { unmount } = render(<RemoteStrip />);
    expect(screen.queryByRole('status') !== null).toBe(shown);
    unmount();
  }
});

it('a longer package starts the count anew', async () => {
  till(3600);
  const first = render(<RemoteStrip />);
  await userEvent.click(screen.getByRole('button', { name: 'Close' }));
  first.unmount();
  till(3600, '2027-03-01T10:00:00');
  render(<RemoteStrip />);
  expect(screen.getByRole('status')).toBeInTheDocument();
});
