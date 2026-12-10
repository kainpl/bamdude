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

let receipts: Record<string, unknown>[];

beforeEach(() => {
  receipts = [];
  server.use(
    http.get('/api/v1/spare-parts/items', () => HttpResponse.json([nozzle])),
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
