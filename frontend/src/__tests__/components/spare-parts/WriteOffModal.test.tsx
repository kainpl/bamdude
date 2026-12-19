/**
 * A write-off from the item page: an issue asks to whom, a part installed in a printer is written
 * off by ticking the parts on the shelf (never the installed ones), and a shortage the server
 * refuses says how much there is.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { WriteOffModal } from '../../../components/spare-parts/WriteOffModal';
import type { SparePartInstance, SparePartItem, SparePartItemStock } from '../../../api/client';

const tube: SparePartItem = {
  id: 6, group_id: 2, group_name: 'PTFE', unit: 'm', installable: false, name: 'PTFE tube Capricorn',
  manufacturer: 'Capricorn', values: [], models: [], universal: true, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};
const nozzle: SparePartItem = { ...tube, id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4' };

function instance(id: number, state: SparePartInstance['state']): SparePartInstance {
  return {
    id, code: `SI-000${id}`, label: null, state, shelf_location: null, prior_hours: 0, batch_id: 1,
    installation_id: state === 'installed' ? 1 : null, printer_id: state === 'installed' ? 1 : null,
    printer_name: state === 'installed' ? 'Alpha' : null, place: null, hours: 0,
  };
}

function stockOf(item: SparePartItem, fresh: number, used: number, instances: SparePartInstance[] = []): SparePartItemStock {
  return { item, new: fresh, used, value: 0, below_min: false, last_receipt_price: null, batches: [], instances, life: { retired: 0, mean_hours: null, on_printers: 0 } };
}

let writeOffs: Record<string, unknown>[];

beforeEach(() => {
  writeOffs = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([{ id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false }])),
    http.post('/api/v1/spare-parts/acts/write-off', async ({ request }) => {
      writeOffs.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 50, code: 'SA-0050', kind: 'issue', amount: -10 }] });
    }),
  );
});

describe('WriteOffModal', () => {
  it('asks to whom an issue goes before it sends it', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<WriteOffModal stock={stockOf(tube, 3, 0)} onClose={onClose} />);
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Kind'), 'issue');
    await user.type(within(dialog).getByLabelText('Quantity'), '1.5');
    await user.type(within(dialog).getByLabelText('Why'), 'for the spare printer');
    await user.click(within(dialog).getByRole('button', { name: 'Write off' }));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Say to whom');
    expect(writeOffs).toHaveLength(0);

    await user.type(within(dialog).getByLabelText('To whom'), 'Bohdan');
    await user.click(within(dialog).getByRole('button', { name: 'Write off' }));
    await waitFor(() => expect(writeOffs).toHaveLength(1));
    expect(writeOffs[0]).toMatchObject({
      kind: 'issue', recipient: 'Bohdan', note: 'for the spare printer', lines: [{ item_id: 6, quantity: 1.5 }],
    });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('lists only the parts on the shelf of an installable item, and no repair', async () => {
    const user = userEvent.setup();
    render(
      <WriteOffModal
        stock={stockOf(nozzle, 1, 1, [instance(7, 'new'), instance(8, 'used'), instance(9, 'installed')])}
        onClose={vi.fn()}
      />,
    );
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('checkbox', { name: /SI-0007/ })).toBeInTheDocument();
    expect(within(dialog).getByRole('checkbox', { name: /SI-0008/ })).toBeInTheDocument();
    expect(within(dialog).queryByRole('checkbox', { name: /SI-0009/ })).not.toBeInTheDocument();
    expect(within(within(dialog).getByLabelText('Kind')).queryByRole('option', { name: 'For a repair' })).not.toBeInTheDocument();

    await user.selectOptions(within(dialog).getByLabelText('Kind'), 'loss');
    await user.click(within(dialog).getByRole('checkbox', { name: /SI-0008/ }));
    await user.type(within(dialog).getByLabelText('Reason'), 'dropped and cracked');
    await user.click(within(dialog).getByRole('button', { name: 'Write off' }));
    await waitFor(() => expect(writeOffs).toHaveLength(1));
    expect(writeOffs[0]).toMatchObject({ kind: 'loss', note: 'dropped and cracked', lines: [{ item_id: 5, instance_ids: [8] }] });
  });

  it('says how much there is when the server finds too little', async () => {
    server.use(
      http.post('/api/v1/spare-parts/acts/write-off', () =>
        HttpResponse.json(
          {
            detail: {
              error: 'not_enough_stock', message: 'There is not enough of this part in stock', item_id: 6, available: 2.5, unit: 'm',
            },
          },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    render(<WriteOffModal stock={stockOf(tube, 3, 0)} onClose={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Quantity'), '3');
    await user.click(within(dialog).getByRole('button', { name: 'Write off' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Only 2.5 m in stock');
  });
});
