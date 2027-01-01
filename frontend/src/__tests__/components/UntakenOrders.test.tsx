/** What a person took at DrukArmy and has no order for: a strip above the requests, only when there is something in it. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { UntakenOrders } from '../../components/drukarmy/UntakenOrders';
import { SHIPMENT, TAKE } from '../fixtures/drukarmy';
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

  it('checks old shipments, warns about request files and shows a refusal from the server', async () => {
    auth.granted.add('orders:read');
    auth.granted.add('orders:update');
    serve([TAKE]);
    const order = { project_id: 12, line_id: 3, product_id: 42, name: 'Assembly', product: 'Case', quantity: 22, issued: 5 };
    server.use(
      http.get('/api/v1/drukarmy/takes/link-options', () =>
        HttpResponse.json([order, { ...order, project_id: 13, line_id: 4, name: 'Older', issued: 4 }]),
      ),
      http.post('/api/v1/drukarmy/takes/900/link', () =>
        HttpResponse.json({ detail: 'The order has changed.' }, { status: 409 }),
      ),
    );
    render(<UntakenOrders connection="a" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Link existing order' }));
    const field = await screen.findByRole('combobox', { name: 'Choose an active order' });
    await screen.findByRole('option', { name: /Assembly/ });
    expect(screen.getByRole('button', { name: /Search by order/ })).toBeVisible();
    fireEvent.change(field, { target: { value: '4' } });
    expect(screen.getByRole('alert')).toHaveTextContent('Reconcile previous shipments');
    expect(screen.queryByRole('button', { name: 'Confirm link' })).toBeNull();
    fireEvent.change(field, { target: { value: '3' } });
    expect(screen.getByText(/Difference of 2 units/)).toBeVisible();
    expect(screen.getByText(/will not download/)).toHaveTextContent('or notify you of changes');
    fireEvent.click(screen.getByRole('button', { name: 'Confirm link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The order has changed.');
  });

  it('gives a take back only after it is confirmed, and the strip is read again', async () => {
    serve([TAKE]);
    const refused: string[] = [];
    server.use(
      http.post('/api/v1/drukarmy/takes/:id/refuse', ({ params }) => {
        refused.push(String(params.id));
        serve([]);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    render(<UntakenOrders connection="a" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Give the request back' }));
    const dialog = await screen.findByRole('dialog', { name: 'Give the request back?' });
    expect(dialog).toHaveTextContent('15 not shipped yet go back to the request');
    expect(dialog).not.toHaveTextContent('order');
    // «Cancel» beside a refusal would say either.
    expect(within(dialog).getAllByRole('button').map(({ textContent }) => textContent)).toEqual(['Keep the request', 'Give the request back']);
    expect(refused).toEqual([]);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Give the request back' }));
    await waitFor(() => expect(screen.queryByRole('region')).toBeNull());
    expect(refused).toEqual(['900']);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('says why a take was not given back, in its window', async () => {
    serve([TAKE]);
    server.use(
      http.post('/api/v1/drukarmy/takes/900/refuse', () =>
        HttpResponse.json({ detail: { error: 'drukarmy_nothing_left', message: 'Nothing is left to print of this PrintArmy take.' } }, { status: 409 }),
      ),
    );
    render(<UntakenOrders connection="a" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Give the request back' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Give the request back' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Nothing is left to print');
  });

  describe('with a parcel on its way', () => {
    const REFUSED = { ...SHIPMENT, quantity: 4, state: 'refused', code: null, reason: 'PrintArmy already has this waybill.', actions: ['retry', 'without_waybill', 'drop'] };
    const waits = { ...TAKE, can_order: false, shipments: [REFUSED] };

    it('gives no new order meanwhile, says why and what to do about the parcel', async () => {
      serve([waits]);
      render(<UntakenOrders connection="a" />);
      const strip = await screen.findByRole('region');
      expect(strip).toHaveTextContent('No new order can be made of it until its parcel is reported to PrintArmy.');
      const parcel = within(strip).getByTestId('parcel');
      expect(parcel).toHaveTextContent('DN-0041');
      expect(parcel).toHaveTextContent('The report was not accepted. PrintArmy already has this waybill.');
      expect(within(strip).getAllByRole('button').map(({ textContent }) => textContent)).toEqual([
        'Give the request back',
        'Retry',
        'Send without the waybill',
        'Do not report',
      ]);
      fireEvent.click(within(strip).getByRole('button', { name: 'Give the request back' }));
      // It does not go by itself, so PrintArmy may never hear of it.
      const dialog = await screen.findByRole('dialog', { name: 'Give the request back?' });
      expect(dialog).toHaveTextContent('15 not shipped yet go back');
      expect(dialog).not.toHaveTextContent('still on its way');
    });

    it('counts what will be shipped all the same when the take is given back', async () => {
      const goes = { ...REFUSED, state: 'waiting', reason: 'PrintArmy did not answer.' };
      const asks = { ...REFUSED, report_id: 7, quantity: 5, state: 'asking', reason: null };
      serve([{ ...waits, shipments: [goes, asks] }]);
      render(<UntakenOrders connection="a" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Give the request back' }));
      const dialog = await screen.findByRole('dialog', { name: 'Give the request back?' });
      expect(dialog).toHaveTextContent('11 not shipped yet go back');
      expect(dialog).toHaveTextContent('A report of 4 pcs is still on its way');
    });

    it('sends it again, and the strip is read again', async () => {
      serve([waits]);
      server.use(
        http.post('/api/v1/drukarmy/reports/6/retry', () => {
          serve([TAKE]);
          return new HttpResponse(null, { status: 204 });
        }),
      );
      render(<UntakenOrders connection="a" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
      expect(await screen.findByRole('button', { name: 'Create an order' })).toBeInTheDocument();
      expect(screen.queryByTestId('parcel')).toBeNull();
    });

    it('leaves it unreported only after a confirmation: there is no order to report it from again', async () => {
      serve([waits]);
      let dropped = 0;
      server.use(
        http.post('/api/v1/drukarmy/reports/6/drop', () => {
          dropped += 1;
          serve([TAKE]);
          return new HttpResponse(null, { status: 204 });
        }),
      );
      render(<UntakenOrders connection="a" />);
      fireEvent.click(await screen.findByRole('button', { name: 'Do not report' }));
      const dialog = await screen.findByRole('dialog', { name: 'Leave the parcel unreported?' });
      expect(dropped).toBe(0);
      fireEvent.click(within(dialog).getByRole('button', { name: 'Do not report' }));
      expect(await screen.findByRole('button', { name: 'Create an order' })).toBeInTheDocument();
      expect([dropped, screen.queryByRole('dialog')]).toEqual([1, null]);
    });

    it('has nothing to give back of a take that is over', async () => {
      serve([{ ...waits, can_refuse: false }]);
      render(<UntakenOrders connection="a" />);
      await screen.findByTestId('parcel');
      expect(screen.queryByRole('button', { name: 'Give the request back' })).toBeNull();
    });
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
