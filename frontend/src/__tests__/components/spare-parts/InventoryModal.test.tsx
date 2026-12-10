/**
 * An inventory sends what it showed as `expected`, and a stock that moved since refuses the count:
 * the dialog then reads the stock again, shows what is there now and says so.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { InventoryModal } from '../../../components/spare-parts/InventoryModal';
import type { SparePartItem, SparePartStockRow } from '../../../api/client';

const grease: SparePartItem = {
  id: 6, group_id: 2, group_name: 'Lubricant', unit: 'ml', installable: false, name: 'Lubricant Super Lube',
  manufacturer: 'Super Lube', values: [], models: [], universal: true, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false,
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
  return { item, new: fresh, used, value: 0, below_min: false, last_receipt_price: 4.5, batches: [], instances };
}

const rows = [
  { ...grease, new: 100, used: 0, value: 0, below_min: false },
  { ...nozzle, new: 1, used: 1, value: 0, below_min: false },
] satisfies SparePartStockRow[];

let greaseNow: number;
let counts: Record<string, unknown>[];
let refuse: boolean;

beforeEach(() => {
  greaseNow = 100;
  counts = [];
  refuse = false;
  server.use(
    http.get('/api/v1/spare-parts/items/6/stock', () => HttpResponse.json(stockOf(grease, greaseNow, 0))),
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
              rows: [{ item_id: 6, expected: 100, actual: 80 }],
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

  it('on a stock that changed it says so and shows what is there now', async () => {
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
    // The count starts over from what is there now: the typed 95 and the ticked part are gone.
    expect(within(dialog).getByLabelText('Counted')).toHaveValue(80);
    expect(within(within(dialog).getByTestId('inventory-item-5')).getByRole('checkbox', { name: /SI-0008/ })).not.toBeChecked();
    expect(onClose).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: 'Record the count' }));
    await waitFor(() => expect(counts).toHaveLength(2));
    expect(counts[1]).toMatchObject({
      lines: [{ item_id: 6, expected: 80, counted: 80 }, { item_id: 5, expected: 2, missing_instance_ids: [] }],
    });
  });
});
