/**
 * A printer's add-ons tab with the stock (spec equipment-wear §2): the accessories from the stock
 * standing on it, each with its parts and an AMS's unit; a serial the printer reports that the
 * stock lacks is an «unaccounted accessory» to receive, one another printer reports too a
 * «conflict». Without «Extended maintenance» the tab is the printer's report alone.
 */
import { describe, expect, it, beforeEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render } from '../utils';
import { server } from '../mocks/server';
import { PrinterAddonsTab } from '../../components/PrinterAddonsTab';
import type { PrinterSettingsGetResponse, SparePartInstallation, SparePartItem } from '../../api/client';

function item(id: number, name: string, kind: SparePartItem['kind']): SparePartItem {
  return {
    id, group_id: id, group_name: name, unit: 'pcs', installable: true, name, manufacturer: 'Bambu', values: [],
    models: [], universal: true, compatible: true, part_number: null, purchase_url: null, shelf_location: null,
    min_quantity: null, note: null, is_archived: false, kind, wear_basis: 'prints', life_units: null,
    depreciate_separately: false,
  };
}

function installed(id: number, of: SparePartItem, patch: Partial<SparePartInstallation> = {}): SparePartInstallation {
  return {
    id, instance_id: 40 + id, instance_code: `SI-00${40 + id}`, label: null, item: of, printer_id: 1, printer_name: 'Alpha',
    place: null, installed_at: '2026-11-01T10:00:00', hours_at_install: 0, install_act_id: 1, downtime_record_id: null,
    removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null, hours_here: 0, hours_total: 0,
    same_place: false, serial: null, carrier_instance_id: null, ams_unit: null, nozzle: null, ...patch,
  };
}

const ams = installed(1, item(6, 'AMS Bambu', 'ams'), { serial: 'AMS-1', ams_unit: 0 });
const filter = installed(2, item(7, 'Filter Bambu', 'accessory'), { serial: 'FLT-1' });
const nozzle = installed(3, item(5, 'Nozzle Bambu 0.4', 'part'));
const cassette = installed(4, item(8, 'Carbon cassette', 'part'), { printer_id: null, carrier_instance_id: 42 });

const data = {
  addons: [
    { name: 'n3f/0', display_name: 'AMS', category: 'ams', image_key: 'ams', hw_ver: null, sw_ver: '1.0', serial: 'AMS-1' },
    { name: 'ahb', display_name: 'AMS Hub', category: 'ams', image_key: 'ams', hw_ver: null, sw_ver: null, serial: 'HUB-9' },
    { name: 'ext', display_name: 'Filter', category: 'acc', image_key: 'ext', hw_ver: null, sw_ver: null, serial: 'FLT-1' },
  ],
} as unknown as PrinterSettingsGetResponse;

let extended: boolean;

beforeEach(() => {
  extended = true;
  server.use(
    http.get('/api/v1/settings/ui-preferences', () =>
      HttpResponse.json({ currency: 'USD', date_format: 'system', time_format: 'system', extended_maintenance_enabled: extended }),
    ),
    http.get('/api/v1/spare-parts/installations', ({ request }) => {
      const url = new URL(request.url);
      if (url.searchParams.get('carrier_instance_id') === '42') return HttpResponse.json([cassette]);
      if (url.searchParams.get('carrier_instance_id')) return HttpResponse.json([]);
      return HttpResponse.json([ams, filter, nozzle]);
    }),
    http.get('/api/v1/printers/1/accessory-marks', () =>
      HttpResponse.json({ conflicts: ['FLT-1'], unaccounted: ['HUB-9'] }),
    ),
    http.get('/api/v1/spare-parts/groups', () => HttpResponse.json([])),
    http.get('/api/v1/spare-parts/items', () => HttpResponse.json([])),
  );
});

describe('PrinterAddonsTab – the stock', () => {
  it('lists the accessories from the stock with their parts and AMS unit', async () => {
    render(<PrinterAddonsTab data={data} printerId={1} onRefetch={() => {}} />);

    const amsRow = await screen.findByTestId('stock-accessory-41');
    expect(amsRow).toHaveTextContent('AMS Bambu');
    expect(amsRow).toHaveTextContent('Unit AMS-A');
    const filterRow = screen.getByTestId('stock-accessory-42');
    expect(await within(filterRow).findByText('Carbon cassette')).toBeInTheDocument();
    expect(screen.queryByTestId('stock-accessory-43')).toBeNull(); // a part on the printer is not an accessory
  });

  it('marks an unaccounted accessory and offers to receive it', async () => {
    render(<PrinterAddonsTab data={data} printerId={1} onRefetch={() => {}} />);

    const hub = await screen.findByTestId('addon-HUB-9');
    expect(await within(hub).findByText('Unaccounted accessory')).toBeInTheDocument();
    await userEvent.click(within(hub).getByRole('button', { name: 'Receive into the stock' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: 'Receipt' })).toBeInTheDocument();
  });

  it('marks a serial another printer reports too', async () => {
    render(<PrinterAddonsTab data={data} printerId={1} onRefetch={() => {}} />);

    const reported = await screen.findByTestId('addon-FLT-1');
    expect(await within(reported).findByText('Conflict')).toBeInTheDocument();
  });

  it('is the printer’s report alone without extended maintenance', async () => {
    extended = false;
    render(<PrinterAddonsTab data={data} printerId={1} onRefetch={() => {}} />);

    await screen.findByTestId('addon-HUB-9');
    expect(screen.queryByText('From the stock')).toBeNull();
    expect(screen.queryByText('Unaccounted accessory')).toBeNull();
  });
});
