/**
 * What an installation does with the price it takes out of the stock (spec equipment-wear §3):
 * the install form says it before saving, from the server's preview — into the printer's value,
 * depreciated on its own, or waiting, with an offer to value the carrier in place for whoever may.
 * An AMS names its unit on the printer; a part may go into an accessory on the printer.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { InstallModal } from '../../components/spare-parts/InstallModal';
import type {
  SparePartInstallation,
  SparePartInstallPreview,
  SparePartItem,
  SparePartItemStock,
} from '../../api/client';

function item(id: number, name: string, patch: Partial<SparePartItem> = {}): SparePartItem {
  return {
    id, group_id: id, group_name: name, unit: 'pcs', installable: true, name, manufacturer: 'Bambu', values: [],
    models: [], universal: true, compatible: true, part_number: null, purchase_url: null, shelf_location: null,
    min_quantity: null, note: null, is_archived: false, kind: 'part', wear_basis: 'prints', life_units: null,
    depreciate_separately: false, ...patch,
  };
}

const plate = item(5, 'Plate Bambu');
const ams = item(6, 'AMS Bambu', { kind: 'ams', wear_basis: 'grams' });
const filter = item(7, 'Filter Bambu', { kind: 'accessory' });

function stockOf(of: SparePartItem): SparePartItemStock {
  return {
    item: of, new: 1, used: 0, value: 12, below_min: false, last_receipt_price: 12, batches: [],
    life: { retired: 0, mean_hours: null, on_printers: 0 },
    instances: [
      { id: 70 + of.id, code: `SI-00${70 + of.id}`, label: null, state: 'new', shelf_location: null, prior_hours: 0,
        batch_id: 1, installation_id: null, printer_id: null, printer_name: null, place: null, hours: 0 },
    ],
  };
}

const filterOnPrinter: SparePartInstallation = {
  id: 30, instance_id: 40, instance_code: 'SI-0040', label: null, item: filter, printer_id: 1, printer_name: 'Alpha',
  place: null, installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: 1, downtime_record_id: null,
  removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null, hours_here: 0, hours_total: 0,
  same_place: false, serial: null, carrier_instance_id: null, ams_unit: null, nozzle: null,
};

let preview: SparePartInstallPreview;
let installs: Record<string, unknown>[];
let previews: URLSearchParams[];

beforeEach(() => {
  preview = { route: 'carrier', carrier: { kind: 'printer', id: 1, label: 'Alpha' }, amount: 12 };
  installs = [];
  previews = [];
  server.use(
    http.get('/api/v1/spare-parts/items', () => HttpResponse.json([plate, ams, filter])),
    http.get('/api/v1/spare-parts/items/:id/stock', ({ params }) =>
      HttpResponse.json(stockOf([plate, ams, filter].find((one) => one.id === Number(params.id))!)),
    ),
    http.get('/api/v1/spare-parts/installations/places', () => HttpResponse.json([])),
    http.get('/api/v1/spare-parts/installations/preview', ({ request }) => {
      previews.push(new URL(request.url).searchParams);
      return HttpResponse.json(preview);
    }),
    http.get('/api/v1/spare-parts/installations', ({ request }) => {
      const url = new URL(request.url);
      // The accessories on the printer: asked without a group.
      return HttpResponse.json(url.searchParams.get('group_id') ? [] : [filterOnPrinter]);
    }),
    http.get('/api/v1/printers/:id/depreciation', () =>
      HttpResponse.json({ flat_rate: null, printer_hours: 10, runtime_hours: 10, standing: null, valuations: [] }),
    ),
    http.get('/api/v1/spare-parts/acts/:id', () => HttpResponse.json({ id: 60, code: 'SA-0060', kind: 'install', lines: [] })),
    http.post('/api/v1/spare-parts/installations', async ({ request }) => {
      installs.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ id: 60, code: 'SA-0060', kind: 'install', printer_id: 1, amount: -12 }] });
    }),
  );
});

async function choose(name: string) {
  render(<InstallModal printerId={1} printerModel="P1S" onClose={() => {}} />);
  const dialog = await screen.findByRole('dialog');
  await userEvent.click(await within(dialog).findByRole('button', { name }));
  return dialog;
}

describe('InstallModal – the money', () => {
  it('says the price goes into the printer’s value', async () => {
    const dialog = await choose('Plate Bambu');

    expect(await within(dialog).findByTestId('install-money')).toHaveTextContent(
      'Its price $12.00 goes into the value of Alpha.',
    );
    expect(previews[0].get('item_id')).toBe('5');
    expect(previews[0].get('printer_id')).toBe('1');
  });

  it('says a part depreciated on its own keeps its price', async () => {
    preview = { route: 'own', carrier: null, amount: 12 };
    const dialog = await choose('Plate Bambu');

    expect(await within(dialog).findByTestId('install-money')).toHaveTextContent('Depreciated on its own: $12.00');
  });

  it('offers to value a printer without a life in place', async () => {
    preview = { route: 'no_life', carrier: { kind: 'printer', id: 1, label: 'Alpha' }, amount: 12 };
    const dialog = await choose('Plate Bambu');

    expect(await within(dialog).findByTestId('install-money')).toHaveTextContent(
      'Alpha has no life or valuation yet: its price $12.00 will reach no print – value it now, or it stays in the repair costs.',
    );
    await userEvent.click(within(dialog).getByRole('button', { name: 'Value Alpha now' }));
    expect(await within(dialog).findByRole('button', { name: 'Commission' })).toBeInTheDocument();
  });

  it('offers no valuation to whoever may not edit the printer', async () => {
    server.use(
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 2, username: 'olga', role: 'user', is_active: true, is_admin: false, groups: [],
          permissions: ['spare_parts:read', 'spare_parts:update', 'printers:read'], created_at: '2026-01-01T00:00:00Z',
        }),
      ),
    );
    preview = { route: 'no_life', carrier: { kind: 'printer', id: 1, label: 'Alpha' }, amount: 12 };
    const dialog = await choose('Plate Bambu');

    await within(dialog).findByTestId('install-money');
    expect(within(dialog).queryByRole('button', { name: 'Value Alpha now' })).toBeNull();
  });

  it('names an AMS’s unit on the printer', async () => {
    const dialog = await choose('AMS Bambu');

    await userEvent.selectOptions(await within(dialog).findByLabelText('AMS unit on the printer'), 'AMS-C');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Install' }));

    await waitFor(() => expect(installs).toHaveLength(1));
    expect(installs[0]).toMatchObject({ printer_id: 1, item_id: 6, ams_unit: 2, carrier_instance_id: null });
  });

  it('puts a part into an accessory on the printer', async () => {
    const dialog = await choose('Plate Bambu');

    await userEvent.selectOptions(await within(dialog).findByLabelText('Where it goes'), 'SI-0040 · Filter Bambu');
    await within(dialog).findByTestId('install-money');
    expect(previews.at(-1)?.get('carrier_instance_id')).toBe('40');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Install' }));

    await waitFor(() => expect(installs).toHaveLength(1));
    expect(installs[0]).toMatchObject({ printer_id: null, carrier_instance_id: 40, item_id: 5 });
  });
});

describe('InstallModal – a new part with a serial', () => {
  function serialledStock(withPlain: boolean): SparePartItemStock {
    const base = stockOf(ams);
    const plainUnit = { ...base.instances[0], id: 80, code: 'SI-0080' };
    const serialledUnit = { ...base.instances[0], id: 81, code: 'SI-0081', serial: 'SN-B' };
    return { ...base, new: withPlain ? 2 : 1, instances: withPlain ? [plainUnit, serialledUnit] : [serialledUnit] };
  }

  it('is offered by its serial and installed by name', async () => {
    server.use(http.get('/api/v1/spare-parts/items/:id/stock', () => HttpResponse.json(serialledStock(true))));
    const dialog = await choose('AMS Bambu');

    expect(await within(dialog).findByRole('radio', { name: /oldest in stock \(1 new\)/ })).toBeChecked();
    await userEvent.click(within(dialog).getByRole('radio', { name: /SN-B/ }));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Install' }));

    await waitFor(() => expect(installs).toHaveLength(1));
    expect(installs[0].instance_id).toBe(81);
    expect(previews.at(-1)?.get('instance_id')).toBe('81');
  });

  it('is never the oldest new one', async () => {
    server.use(http.get('/api/v1/spare-parts/items/:id/stock', () => HttpResponse.json(serialledStock(false))));
    const dialog = await choose('AMS Bambu');

    const oldest = await within(dialog).findByRole('radio', { name: /oldest in stock \(0 new\)/ });
    expect(oldest).toBeDisabled();
    expect(oldest).not.toBeChecked();
    expect(within(dialog).getByRole('radio', { name: /SN-B/ })).not.toBeChecked();
  });
});
