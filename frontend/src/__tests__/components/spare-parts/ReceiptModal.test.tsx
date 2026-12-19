/**
 * A receipt's form: a part installed in a printer comes in whole units, and a unit price is
 * required — 0 is a price, an empty field is not. What the form refuses never reaches the server.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { ReceiptModal } from '../../../components/spare-parts/ReceiptModal';

const nozzle = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false,
};

const filter = {
  ...nozzle, id: 6, group_id: 2, group_name: 'Filter', name: 'Filter Bambu', models: [], universal: true,
  kind: 'accessory', wear_basis: 'prints', life_units: null, depreciate_separately: false,
};

let receipts: Record<string, unknown>[];

beforeEach(() => {
  receipts = [];
  server.use(
    http.get('/api/v1/spare-parts/items', () => HttpResponse.json([nozzle, filter])),
    http.post('/api/v1/spare-parts/acts/receipt', async ({ request }) => {
      receipts.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 1, code: 'SA-0001', kind: 'receipt', amount: 0 }] });
    }),
  );
});

async function openWithNozzle() {
  const user = userEvent.setup();
  const onClose = vi.fn();
  render(<ReceiptModal groups={[]} onClose={onClose} />);
  const dialog = await screen.findByRole('dialog');
  await user.click(await within(dialog).findByRole('button', { name: 'Nozzle Bambu 0.4' }));
  return { user, dialog, onClose };
}

describe('ReceiptModal', () => {
  it('refuses 2.5 of a part installed in a printer and sends 2', async () => {
    const { user, dialog, onClose } = await openWithNozzle();
    const quantity = within(dialog).getByLabelText('Quantity');
    await user.clear(quantity);
    await user.type(quantity, '2.5');
    await user.type(within(dialog).getByLabelText('Unit price'), '120');
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('whole units');
    expect(receipts).toHaveLength(0);

    await user.clear(quantity);
    await user.type(quantity, '2');
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));
    await waitFor(() => expect(receipts).toHaveLength(1));
    expect(receipts[0]).toMatchObject({ lines: [{ item_id: 5, quantity: 2, unit_price: 120 }] });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('takes an accessory’s serials and warns its price goes into the printer', async () => {
    const user = userEvent.setup();
    render(<ReceiptModal groups={[]} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.click(await within(dialog).findByRole('button', { name: 'Filter Bambu' }));

    expect(within(dialog).getByTestId('receipt-not-separate-0')).toHaveTextContent(
      'Filter Bambu is not depreciated separately',
    );
    const quantity = within(dialog).getByLabelText('Quantity');
    await user.clear(quantity);
    await user.type(quantity, '2');
    await user.type(within(dialog).getByLabelText('Unit price'), '30');
    await user.type(within(dialog).getByLabelText('Serial numbers'), 'F-1, F-2, F-3');
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('More serial numbers than units');

    await user.clear(within(dialog).getByLabelText('Serial numbers'));
    await user.type(within(dialog).getByLabelText('Serial numbers'), 'F-1{Enter}F-2');
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));
    await waitFor(() => expect(receipts).toHaveLength(1));
    expect(receipts[0]).toMatchObject({ lines: [{ item_id: 6, quantity: 2, unit_price: 30, serials: ['F-1', 'F-2'] }] });
  });

  it('opens with a serial the printer reported', async () => {
    render(<ReceiptModal groups={[]} onClose={vi.fn()} initialSerial="HUB-7" />);
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(await within(dialog).findByRole('button', { name: 'Filter Bambu' }));

    expect(within(dialog).getByLabelText('Serial numbers')).toHaveValue('HUB-7');
  });

  it('refuses an empty price and sends a price of 0', async () => {
    const { user, dialog } = await openWithNozzle();
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Give a unit price in every row');
    expect(receipts).toHaveLength(0);

    await user.type(within(dialog).getByLabelText('Unit price'), '0');
    await user.click(within(dialog).getByRole('button', { name: 'Receive' }));
    await waitFor(() => expect(receipts).toHaveLength(1));
    expect(receipts[0]).toMatchObject({ occurred_at: null, lines: [{ item_id: 5, quantity: 1, unit_price: 0 }] });
  });
});
