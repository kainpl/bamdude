/** What a person took at DrukArmy and has no order for: a strip above the requests, only when there is something in it. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { UntakenOrders } from '../../components/drukarmy/UntakenOrders';
import { TAKE } from '../fixtures/drukarmy';
import { server } from '../mocks/server';
import { render } from '../utils';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ ...actual.useAuth(), hasPermission: (right: string) => auth.granted.has(right) }) };
});
const RIGHTS = ['drukarmy:auth', 'orders:create', 'products:create', 'products:update', 'library:upload'];

let asked = 0;
const serve = (takes: object[] | null) => {
  server.use(
    http.get('/api/v1/drukarmy/takes', () => {
      asked += 1;
      return takes ? HttpResponse.json(takes) : HttpResponse.json({ detail: { error: 'x', message: 'PrintArmy did not answer.' } }, { status: 502 });
    }),
    http.get('/api/v1/drukarmy/settings', () => HttpResponse.json({ kind: 'own', folder_id: null, path: 'PrintArmy' })),
  );
};

beforeEach(() => {
  asked = 0;
  auth.granted = new Set(RIGHTS);
});

describe('UntakenOrders', () => {
  it('shows the strip only when there is something in it', async () => {
    serve([]);
    const { container, unmount } = render(<UntakenOrders connection="a" />);
    await waitFor(() => expect(asked).toBe(1));
    expect(container.querySelector('section')).toBeNull();
    unmount();

    serve([TAKE, { ...TAKE, take_id: 901, code: 'W2', options: [], reserved: 3, shipped: 0 }]);
    render(<UntakenOrders connection="a" />);
    const strip = await screen.findByRole('region', { name: 'Taken by you: 2 without an order' });
    const [first, second] = within(strip).getAllByRole('listitem');
    expect(first).toHaveTextContent('W12345 Case · 600, black');
    expect(first).toHaveTextContent('20 taken · 5 shipped');
    expect(second).toHaveTextContent('3 taken');
    expect(second).not.toHaveTextContent('shipped');
  });

  it('opens the dialog of the take that was pressed', async () => {
    serve([TAKE, { ...TAKE, take_id: 901, code: 'W2' }]);
    render(<UntakenOrders connection="a" />);
    const strip = await screen.findByRole('region');
    fireEvent.click(within(within(strip).getAllByRole('listitem')[1]).getByRole('button', { name: 'Create an order' }));
    const dialog = await screen.findByRole('dialog', { name: 'Create an order' });
    expect(dialog).toHaveTextContent('W2');
  });

  it('says that it could not be read, and asks again', async () => {
    serve(null);
    render(<UntakenOrders connection="a" />);
    expect(await screen.findByRole('alert')).toHaveTextContent('PrintArmy did not answer.');
    serve([TAKE]);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('region')).toBeInTheDocument();
  });

  it.each(RIGHTS)('asks nothing for a person without %s', async (right) => {
    serve([TAKE]);
    auth.granted.delete(right);
    const { container } = render(<UntakenOrders connection="a" />);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(asked).toBe(0);
    expect(container.querySelector('section')).toBeNull();
  });
});
