/**
 * «Списати» (spec workshop-write-offs-and-manual-issue, items 12–17, 22): rows ticked from
 * the server's shelves, one reason, one act — and a shelf that changed since it was read
 * refuses the whole request, keeping the dialog and marking the rows.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { api, ApiError } from '../../../api/client';
import type { PickablePage } from '../../../api/client';
import { WriteOffDialog } from '../../../components/stock/WriteOffDialog';
import { pipeItem } from './stockFixtures';

const shelves: PickablePage = {
  items: [
    {
      product_id: 1,
      product_name: 'Pipe',
      sku: 'PP-1',
      rows: [
        { kind: 'item', id: 5, label: 'SK-0005', configuration: pipeItem.configuration, free: 3, manual_reserved: 0 },
        { kind: 'part', id: 11, label: 'flask', configuration: null, free: 4, manual_reserved: 0 },
      ],
    },
  ],
  meta: { total: 1, current_page: 1, per_page: 25, last_page: 1 },
};

const submit = () => screen.getByTestId('write-off-submit');
const reason = () => screen.getByLabelText('Reason');

describe('WriteOffDialog', () => {
  let create: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getStockPickable').mockResolvedValue(shelves);
    create = vi.spyOn(api, 'createWriteOff').mockResolvedValue({ id: 7, code: 'WO-0007', units: 7 });
  });

  it('a product ticks all its rows, each at everything there', async () => {
    render(<WriteOffDialog onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Pipe/ }));
    expect(screen.getByLabelText('Quantity: Pipe · SK-0005 · Tail: straight')).toHaveValue(3);
    expect(screen.getByLabelText('Quantity: Pipe · flask')).toHaveValue(4);
    expect(screen.getByText('Picked: 2 rows, 7 pcs')).toBeInTheDocument();
  });

  it('a position whose configuration has its own SKU names it (spec workshop-variant-skus, rule 12)', async () => {
    vi.spyOn(api, 'getStockPickable').mockResolvedValue({
      ...shelves,
      items: [{ ...shelves.items[0], rows: [{ ...shelves.items[0].rows[0], sku: 'PP-1-L' }, shelves.items[0].rows[1]] }],
    });
    render(<WriteOffDialog onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Pipe/ }));
    expect(screen.getByLabelText('Quantity: Pipe · SK-0005 · PP-1-L · Tail: straight')).toHaveValue(3);
    expect(screen.getByLabelText('Quantity: Pipe · flask')).toHaveValue(4);
  });

  it('«select all on this page» ticks every row of the page, and again clears them (spec item 23)', async () => {
    vi.spyOn(api, 'getStockPickable').mockResolvedValue({
      ...shelves,
      items: [
        ...shelves.items,
        {
          product_id: 2,
          product_name: 'Lamp',
          sku: null,
          rows: [{ kind: 'part', id: 21, label: 'shade', configuration: null, free: 2, manual_reserved: 0 }],
        },
      ],
      meta: { ...shelves.meta, total: 2 },
    });
    render(<WriteOffDialog onClose={() => {}} />);
    const all = await screen.findByRole('checkbox', { name: 'Select all on this page' });
    fireEvent.click(all);
    expect(screen.getByText('Picked: 3 rows, 9 pcs')).toBeInTheDocument();
    fireEvent.click(all);
    expect(screen.queryByText(/Picked: [1-9]/)).toBeNull();
  });

  it('waits for a reason, then sends every row with what it showed', async () => {
    render(<WriteOffDialog onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Pipe/ }));
    expect(submit()).toBeDisabled();
    expect(submit()).toHaveAccessibleDescription('A write-off says why');
    fireEvent.change(reason(), { target: { value: ' flooded ' } });
    fireEvent.change(screen.getByLabelText('Quantity: Pipe · flask'), { target: { value: '2' } });
    expect(submit()).toBeEnabled();
    fireEvent.click(submit());
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        note: 'flooded',
        lines: [
          { item_id: 5, qty: 3, expected: 3 },
          { part_id: 11, qty: 2, expected: 4 },
        ],
      }),
    );
  });

  it('a quantity above what is there waits and says why', async () => {
    render(<WriteOffDialog onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'flask free 4' }));
    fireEvent.change(reason(), { target: { value: 'x' } });
    fireEvent.change(screen.getByLabelText('Quantity: Pipe · flask'), { target: { value: '5' } });
    expect(submit()).toBeDisabled();
    expect(submit()).toHaveAccessibleDescription('Each quantity is a whole number from 1 to what is there');
  });

  it('a changed shelf keeps the dialog, reads the shelves again and marks the rows with their new figures', async () => {
    const refusal = new ApiError('Stock changed since it was read', 409);
    refusal.code = 'stock_changed';
    refusal.stockRows = [{ kind: 'part', id: 11, from_reserve: false, expected: 4, current: 1 }];
    create.mockRejectedValueOnce(refusal);
    const pickable = vi.spyOn(api, 'getStockPickable');
    const onClose = vi.fn();
    render(<WriteOffDialog onClose={onClose} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Pipe/ }));
    fireEvent.change(reason(), { target: { value: 'flooded' } });
    const reads = pickable.mock.calls.length;
    fireEvent.click(submit());
    expect(await screen.findByRole('alert')).toHaveTextContent('Stock changed since it was read');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByText('Changed: was 4, now 1')).toBeInTheDocument();
    expect(screen.getByLabelText('Quantity: Pipe · flask')).toHaveValue(1);
    await waitFor(() => expect(pickable.mock.calls.length).toBeGreaterThan(reads));
    fireEvent.click(submit());
    await waitFor(() =>
      expect(create).toHaveBeenLastCalledWith({
        note: 'flooded',
        lines: [
          { item_id: 5, qty: 3, expected: 3 },
          { part_id: 11, qty: 1, expected: 1 },
        ],
      }),
    );
  });

  it('a recorded act names its code and opens', async () => {
    render(<WriteOffDialog onClose={() => {}} />);
    fireEvent.click(await screen.findByRole('checkbox', { name: /Pipe/ }));
    fireEvent.change(reason(), { target: { value: 'flooded' } });
    fireEvent.click(submit());
    const done = await screen.findByRole('dialog', { name: 'Write-off recorded' });
    expect(done).toHaveTextContent('Write-off WO-0007 recorded');
    expect(screen.getByRole('button', { name: 'Open' })).toBeInTheDocument();
  });
});
