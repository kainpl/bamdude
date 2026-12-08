/**
 * «Видати» (spec workshop-write-offs-and-manual-issue, items 18–19, 22): several positions and
 * loose parts to one customer, one dispatch note; the recipient starts as the customer's main
 * contact (WS-13 E12 G05, carried over from the one-position issue).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render } from '../../utils';
import { api } from '../../../api/client';
import type { PickablePage } from '../../../api/client';
import { IssueDialog } from '../../../components/stock/IssueDialog';
import { pipeItem } from './stockFixtures';

const shelves: PickablePage = {
  items: [
    {
      product_id: 1,
      product_name: 'Pipe',
      sku: 'PP-1',
      rows: [
        { kind: 'item', id: 5, label: 'SK-0005', configuration: pipeItem.configuration, free: 3, manual_reserved: 2 },
        { kind: 'part', id: 11, label: 'flask', configuration: null, free: 4, manual_reserved: 0 },
      ],
    },
  ],
  meta: { total: 1, current_page: 1, per_page: 25, last_page: 1 },
};

const acme = {
  id: 9,
  name: 'ACME',
  contacts: [
    { id: 1, name: 'Ivan', phone: '+380', delivery_method_name: 'Nova Poshta', delivery_details: 'Branch 5' },
    { id: 2, name: 'Olena', phone: null, delivery_method_name: null, delivery_details: null },
  ],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

const submit = () => screen.getByTestId('issue-submit');

async function pickCustomer() {
  await screen.findByRole('option', { name: 'CU-0009 · ACME' });
  fireEvent.change(screen.getByLabelText('Customer'), { target: { value: '9' } });
}

describe('IssueDialog', () => {
  let create: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getStockPickable').mockResolvedValue(shelves);
    vi.spyOn(api, 'getCustomerOptions').mockResolvedValue([{ id: 9, code: 'CU-0009', name: 'ACME' }] as never);
    vi.spyOn(api, 'getDeliveryMethods').mockResolvedValue([]);
    vi.spyOn(api, 'getCustomer').mockResolvedValue({ id: 9, name: 'ACME', contacts: [] } as never);
    create = vi.spyOn(api, 'createManualIssue').mockResolvedValue({ issue_id: 7, issue_code: 'DN-0007', units: 3 });
  });

  it('opened from a position, that position starts picked', async () => {
    render(<IssueDialog initialItem={pipeItem} onClose={() => {}} />);
    expect(await screen.findByLabelText('Quantity: Pipe · SK-0005 · Tail: straight')).toHaveValue(null);
    expect(screen.getByText('Picked: 1 row, 0 pcs')).toBeInTheDocument();
  });

  it('names its customer – without one the primary waits and says why', async () => {
    render(<IssueDialog initialItem={pipeItem} onClose={() => {}} />);
    fireEvent.change(await screen.findByLabelText('Quantity: Pipe · SK-0005 · Tail: straight'), { target: { value: '1' } });
    expect(submit()).toBeDisabled();
    expect(submit()).toHaveAccessibleDescription('An issue names its customer.');
  });

  it('a «from reserve» row sends its reserve as expected; a row left empty is not sent', async () => {
    render(<IssueDialog onClose={() => {}} />);
    await pickCustomer();
    fireEvent.click(await screen.findByRole('checkbox', { name: /from the manual reservation/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'flask free 4' }));
    fireEvent.change(screen.getByLabelText('Quantity: Pipe · SK-0005 · Tail: straight · from the manual reservation'), {
      target: { value: '2' },
    });
    await waitFor(() => expect(submit()).toBeEnabled());
    fireEvent.click(submit());
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        customer_id: 9,
        recipient: { name: null, phone: null, delivery_method: null, delivery_details: null, contact_id: null },
        waybill: null,
        lines: [{ item_id: 5, qty: 2, expected: 2, from_reserve: true }],
      }),
    );
  });

  it('without a quantity on any row the primary waits', async () => {
    render(<IssueDialog initialItem={pipeItem} onClose={() => {}} />);
    await pickCustomer();
    expect(submit()).toBeDisabled();
    expect(submit()).toHaveAccessibleDescription('Type a quantity for at least one row');
  });

  it('takes the main contact as the recipient and sends the waybill', async () => {
    vi.spyOn(api, 'getCustomer').mockResolvedValue(acme as never);
    render(<IssueDialog initialItem={pipeItem} onClose={() => {}} />);
    await pickCustomer();
    await waitFor(() => expect(screen.getByLabelText('Recipient name')).toHaveValue('Ivan'));
    expect(screen.getByLabelText('Waybill no.')).toHaveAttribute('maxLength', '24');
    fireEvent.change(screen.getByLabelText('Waybill no.'), { target: { value: '2045' } });
    fireEvent.change(screen.getByLabelText('Quantity: Pipe · SK-0005 · Tail: straight'), { target: { value: '3' } });
    await waitFor(() => expect(submit()).toBeEnabled());
    fireEvent.click(submit());
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        customer_id: 9,
        recipient: {
          name: 'Ivan',
          phone: '+380',
          delivery_method: 'Nova Poshta',
          delivery_details: 'Branch 5',
          contact_id: 1,
        },
        waybill: '2045',
        lines: [{ item_id: 5, qty: 3, expected: 3 }],
      }),
    );
  });

  it('while the contacts are read it says so, and the fields stay open', async () => {
    vi.spyOn(api, 'getCustomer').mockReturnValue(new Promise(() => {}) as never);
    render(<IssueDialog onClose={() => {}} />);
    await pickCustomer();
    expect(await screen.findByText('Reading the contacts…')).toBeInTheDocument();
    expect(screen.getByLabelText('Recipient name')).toBeEnabled();
  });

  it('contacts that failed say so with a retry; nothing is filled in silently', async () => {
    vi.spyOn(api, 'getCustomer').mockRejectedValueOnce(new Error('HTTP 500')).mockResolvedValue(acme as never);
    render(<IssueDialog onClose={() => {}} />);
    await pickCustomer();
    const note = await screen.findByText('Could not load the contacts');
    expect(screen.getByLabelText('Recipient name')).toHaveValue('');
    fireEvent.click(within(note.closest('[data-testid="stock-move-contacts"]') as HTMLElement).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.getByLabelText('Recipient name')).toHaveValue('Ivan'));
  });

  it('what the operator typed is never overwritten by contacts that arrive later', async () => {
    const read = deferred<typeof acme>();
    vi.spyOn(api, 'getCustomer').mockReturnValue(read.promise as never);
    render(<IssueDialog onClose={() => {}} />);
    await pickCustomer();
    fireEvent.change(screen.getByLabelText('Recipient name'), { target: { value: 'Petro' } });
    await act(async () => read.resolve(acme));
    expect(screen.getByLabelText('Recipient name')).toHaveValue('Petro');
  });

  it('a cached customer is read again at the pick: «reading…» until it answers, then its contact', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
    client.setQueryData(['customer-recipient', 9], {
      ...acme,
      contacts: [{ id: 1, name: 'Old', phone: null, delivery_method_name: null, delivery_details: null }],
    });
    const read = deferred<typeof acme>();
    const get = vi.spyOn(api, 'getCustomer').mockReturnValue(read.promise as never);
    render(
      <QueryClientProvider client={client}>
        <IssueDialog onClose={() => {}} />
      </QueryClientProvider>,
    );
    await pickCustomer();
    await waitFor(() => expect(get).toHaveBeenCalledWith(9));
    expect(screen.getByText('Reading the contacts…')).toBeInTheDocument();
    await act(async () => read.resolve(acme));
    await waitFor(() => expect(screen.getByLabelText('Recipient name')).toHaveValue('Ivan'));
  });

  it('an issue names the dispatch note it made', async () => {
    const onClose = vi.fn();
    render(<IssueDialog initialItem={pipeItem} onClose={onClose} />);
    await pickCustomer();
    fireEvent.change(await screen.findByLabelText('Quantity: Pipe · SK-0005 · Tail: straight'), { target: { value: '3' } });
    await waitFor(() => expect(submit()).toBeEnabled());
    fireEvent.click(submit());
    expect(await screen.findByRole('dialog', { name: 'Dispatch note issued' })).toHaveTextContent('DN-0007 · 3 pcs');
    expect(onClose).not.toHaveBeenCalled();
  });
});
