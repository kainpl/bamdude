/**
 * An inventory sends what it showed as `expected` — what it read first, not a later background
 * read — and its count starts from the exact stock. A stock that moved since refuses the count:
 * the dialog reads again only the rows the server names, starts those over, marks them and says
 * so; the other rows keep what the person counted.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, screen, waitFor, within } from '@testing-library/react';
import { focusManager } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { InventoryModal } from '../../../components/spare-parts/InventoryModal';
import type { SparePartItem, SparePartStockRow } from '../../../api/client';

const grease: SparePartItem = {
  id: 6, group_id: 2, group_name: 'Lubricant', unit: 'ml', installable: false, name: 'Lubricant Super Lube',
  manufacturer: 'Super Lube', values: [], models: [], universal: true, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};
const nozzle: SparePartItem = {
  ...grease, id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  universal: false, models: ['P1S'],
};

function instance(id: number, state: 'new' | 'used') {
  return {
    id, code: `SI-000${id}`, label: null, state, shelf_location: null, prior_hours: 0, batch_id: 1,
    installation_id: null, printer_id: null, printer_name: null, place: null, hours: 0,
  };
}

function stockOf(item: SparePartItem, fresh: number, used: number, instances: ReturnType<typeof instance>[] = []) {
  return { item, new: fresh, used, value: 0, below_min: false, last_receipt_price: 4.5, batches: [], instances, life: { retired: 0, mean_hours: null, on_printers: 0 } };
}

const rows = [
  { ...grease, new: 100, used: 0, value: 0, below_min: false },
  { ...nozzle, new: 1, used: 1, value: 0, below_min: false },
] satisfies SparePartStockRow[];

let greaseNow: number;
let greaseReads: number;
let counts: Record<string, unknown>[];
let refuse: boolean;

afterEach(() => {
  focusManager.setFocused(undefined);
});

beforeEach(() => {
  greaseNow = 100;
  greaseReads = 0;
  counts = [];
  refuse = false;
  server.use(
    http.get('/api/v1/spare-parts/items/6/stock', () => {
      greaseReads += 1;
      return HttpResponse.json(stockOf(grease, greaseNow, 0));
    }),
    http.get('/api/v1/spare-parts/items/5/stock', () =>
      HttpResponse.json(stockOf(nozzle, 1, 1, [instance(7, 'new'), instance(8, 'used')])),
    ),
    http.post('/api/v1/spare-parts/acts/inventory', async ({ request }) => {
      counts.push((await request.json()) as Record<string, unknown>);
      if (refuse) {
        refuse = false;
        greaseNow = 80;
        return HttpResponse.json(
          {
            detail: {
              error: 'stock_changed',
              message: 'The stock has changed since it was shown; count again',
              rows: [{ kind: 'spare_part', id: 6, expected: 100, current: 80 }],
            },
          },
          { status: 409 },
        );
      }
      return HttpResponse.json({ acts: [{ id: 3, code: 'SA-0003', kind: 'inventory', amount: 0 }] });
    }),
  );
});

describe('InventoryModal', () => {
  it('sends what it showed as expected, the counted quantity and the missing parts', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<InventoryModal rows={rows} onClose={onClose} />);
    const dialog = await screen.findByRole('dialog');
    const counted = await within(dialog).findByLabelText('Counted');
    expect(counted).toHaveValue(100);
    await user.clear(counted);
    await user.type(counted, '95');
    await user.click(within(within(dialog).getByTestId('inventory-item-5')).getByRole('checkbox', { name: /SI-0008/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));

    await waitFor(() => expect(counts).toHaveLength(1));
    expect(counts[0]).toMatchObject({
      lines: [
        { item_id: 6, expected: 100, counted: 95 },
        { item_id: 5, expected: 2, missing_instance_ids: [8], surplus: 0 },
      ],
    });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('on a stock that changed it reads again only the rows named, marks them and keeps the rest', async () => {
    refuse = true;
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<InventoryModal rows={rows} onClose={onClose} />);
    const dialog = await screen.findByRole('dialog');
    const counted = await within(dialog).findByLabelText('Counted');
    await user.clear(counted);
    await user.type(counted, '95');
    await user.click(within(within(dialog).getByTestId('inventory-item-5')).getByRole('checkbox', { name: /SI-0008/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));

    expect(await within(dialog).findByRole('status')).toHaveTextContent('The stock has changed');
    await waitFor(() => expect(within(dialog).getByTestId('inventory-expected-6')).toHaveTextContent('In stock: 80 ml'));
    // The changed row starts over from what is there now and is marked; the other keeps its tick.
    expect(within(dialog).getByLabelText('Counted')).toHaveValue(80);
    expect(within(dialog).getByTestId('inventory-item-6')).toHaveTextContent('Changed since it was shown');
    const nozzleRow = within(dialog).getByTestId('inventory-item-5');
    expect(within(nozzleRow).getByRole('checkbox', { name: /SI-0008/ })).toBeChecked();
    expect(nozzleRow).not.toHaveTextContent('Changed since it was shown');
    expect(onClose).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));
    await waitFor(() => expect(counts).toHaveLength(2));
    expect(counts[1]).toMatchObject({
      lines: [{ item_id: 6, expected: 80, counted: 80 }, { item_id: 5, expected: 2, missing_instance_ids: [8] }],
    });
  });

  it('keeps what it showed when the stock is read again in the background', async () => {
    const user = userEvent.setup();
    render(<InventoryModal rows={rows} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByLabelText('Counted')).toHaveValue(100);

    // Somebody wrote 10 ml off meanwhile, and the window comes back into focus.
    greaseNow = 90;
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await new Promise((resolve) => setTimeout(resolve, 100));
    // Nothing read the stock again behind the count.
    expect(greaseReads).toBe(1);

    expect(within(dialog).getByTestId('inventory-expected-6')).toHaveTextContent('In stock: 100 ml');
    expect(within(dialog).getByLabelText('Counted')).toHaveValue(100);
    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));
    await waitFor(() => expect(counts).toHaveLength(1));
    // The count the person made was against 100: the server is the one to say it moved.
    expect(counts[0]).toMatchObject({ lines: [{ item_id: 6, expected: 100, counted: 100 }, { item_id: 5 }] });
  });

  it('starts the count from the exact stock, so an untouched row records no difference', async () => {
    greaseNow = 0.333333;
    const user = userEvent.setup();
    render(<InventoryModal rows={rows} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByLabelText('Counted')).toHaveValue(0.333333);

    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));
    await waitFor(() => expect(counts).toHaveLength(1));
    expect(counts[0]).toMatchObject({ lines: [{ item_id: 6, expected: 0.333333, counted: 0.333333 }, { item_id: 5 }] });
  });
});
