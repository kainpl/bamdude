/**
 * Installing a part on a printer: the part of the same group at the same place is ticked as
 * replaced — the tick can be cleared — and a ticked one is not saved until its destination is
 * chosen. A new part goes oldest first (no instance), a used one by its id.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { InstallModal } from '../../../components/spare-parts/InstallModal';
import type { SparePartInstance, SparePartInstallation, SparePartItem, SparePartItemStock } from '../../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: null,
  purchase_url: null, shelf_location: null, min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};

function instance(id: number, state: SparePartInstance['state'], hours = 0): SparePartInstance {
  return {
    id, code: `SI-000${id}`, label: null, state, shelf_location: null, prior_hours: 0, batch_id: 1,
    installation_id: null, printer_id: null, printer_name: null, place: null, hours,
  };
}

const stock: SparePartItemStock = {
  item: nozzle, new: 1, used: 1, value: 120, below_min: false, last_receipt_price: 120, batches: [],
  life: { retired: 0, mean_hours: null, on_printers: 0 },
  instances: [instance(7, 'new'), instance(8, 'used', 120)],
};

function onPrinter(place: string | null): SparePartInstallation {
  return {
    id: 20, instance_id: 3, instance_code: 'SI-0003', label: null, item: nozzle, printer_id: 1, printer_name: 'Alpha',
    place: 'left hotend', installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: 1,
    downtime_record_id: null, removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null,
    hours_here: 200, hours_total: 200, same_place: place === 'left hotend',
  };
}

let installs: Record<string, unknown>[];

beforeEach(() => {
  installs = [];
  server.use(
    http.get('/api/v1/spare-parts/items', () => HttpResponse.json([nozzle])),
    http.get('/api/v1/spare-parts/items/5/stock', () => HttpResponse.json(stock)),
    http.get('/api/v1/spare-parts/installations/places', () => HttpResponse.json(['left hotend', 'right hotend'])),
    http.get('/api/v1/spare-parts/installations', ({ request }) => {
      const url = new URL(request.url);
      return HttpResponse.json([onPrinter(url.searchParams.get('place'))]);
    }),
    http.get('/api/v1/printers/', () =>
      HttpResponse.json([
        { id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false },
        { id: 2, name: 'Beta', model: 'P1S', is_active: true, archived: false },
      ]),
    ),
    http.get('/api/v1/spare-parts/acts/60', () =>
      HttpResponse.json({
        id: 60, code: 'SA-0060', kind: 'install', lines: [{ id: 1, item_id: 5, instance_id: 7, instance_code: 'SI-0007', quantity: -1 }],
      }),
    ),
    http.post('/api/v1/spare-parts/installations', async ({ request }) => {
      installs.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 60, code: 'SA-0060', kind: 'install', printer_id: 1, amount: -120 }] });
    }),
  );
});

async function openAndChoose() {
  const user = userEvent.setup();
  const onClose = vi.fn();
  render(<InstallModal printerId={1} printerModel="P1S" onClose={onClose} />);
  const dialog = await screen.findByRole('dialog');
  await user.click(await within(dialog).findByRole('button', { name: 'Nozzle Bambu 0.4' }));
  await user.type(await within(dialog).findByLabelText('Place'), 'left hotend');
  const replaced = await within(dialog).findByTestId('install-replace-20');
  await waitFor(() => expect(within(replaced).getByRole('checkbox')).toBeChecked());
  return { user, dialog, replaced, onClose };
}

describe('InstallModal', () => {
  it('ticks the part at the same place and wants its destination before saving', async () => {
    const { user, dialog, onClose } = await openAndChoose();
    await user.click(within(dialog).getByRole('button', { name: 'Install' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Choose where the removed part goes');
    expect(installs).toHaveLength(0);

    await user.click(within(dialog).getByRole('radio', { name: 'To the stock, used' }));
    await user.click(within(dialog).getByRole('button', { name: 'Install' }));
    await waitFor(() => expect(installs).toHaveLength(1));
    expect(installs[0]).toMatchObject({
      printer_id: 1, item_id: 5, place: 'left hotend',
      replace: { installation_id: 20, destination: { kind: 'stock' } },
    });
    expect(installs[0].instance_id ?? null).toBeNull();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('sends no replacement once the tick is cleared, and a used part by its id', async () => {
    const { user, dialog, replaced } = await openAndChoose();
    await user.click(within(replaced).getByRole('checkbox'));
    await user.click(within(dialog).getByRole('radio', { name: /SI-0008/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Install' }));
    await waitFor(() => expect(installs).toHaveLength(1));
    expect(installs[0]).toMatchObject({ printer_id: 1, item_id: 5, instance_id: 8, place: 'left hotend' });
    expect(installs[0].replace ?? null).toBeNull();
  });
});
