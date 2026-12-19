/**
 * An item's page: what is left and what it is worth, its batches with the act each came by, its
 * parts with their hours and the printer one is on, and the item's own acts. A part's label is
 * edited in place. An installable item shows its service life; a part's row opens its history on
 * printers, with BamDude's removal codes in the reader's language and a person's reason as typed.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { Route, Routes } from 'react-router';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SparePartItemPage } from '../../pages/SparePartItemPage';
import type { SparePartInstallation, SparePartInstance, SparePartItem, SparePartItemStock } from '../../api/client';

const nozzle: SparePartItem = {
  id: 5, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: true, name: 'Nozzle Bambu 0.4',
  manufacturer: 'Bambu', values: [], models: ['P1S'], universal: false, compatible: true, part_number: 'FAP014',
  purchase_url: null, shelf_location: 'B2', min_quantity: 2, note: null, is_archived: false, kind: 'part', wear_basis: null, life_units: null, depreciate_separately: false,
};

function instance(id: number, state: SparePartInstance['state'], extra: Partial<SparePartInstance> = {}): SparePartInstance {
  return {
    id, code: `SI-000${id}`, label: null, state, shelf_location: null, prior_hours: 0, batch_id: 3,
    installation_id: null, printer_id: null, printer_name: null, place: null, hours: 0, ...extra,
  };
}

const stock: SparePartItemStock = {
  item: nozzle, new: 1, used: 0, value: 120, below_min: true, last_receipt_price: 120,
  batches: [
    {
      id: 3, received_at: '2026-12-01T10:00:00', quantity_received: 2, quantity_remaining: 1, unit_price: 120,
      act_id: 42, act_code: 'SA-0042', act_kind: 'receipt', supplier: 'Parts shop',
    },
  ],
  instances: [
    instance(7, 'new'),
    instance(8, 'installed', { label: 'left', printer_id: 1, printer_name: 'Alpha', place: 'left hotend', hours: 312.5 }),
  ],
  life: { retired: 3, mean_hours: 812.5, on_printers: 1 },
};

function installation(id: number, extra: Partial<SparePartInstallation>): SparePartInstallation {
  return {
    id, instance_id: 8, instance_code: 'SI-0008', label: 'left', item: nozzle, printer_id: 1, printer_name: 'Alpha',
    place: 'left hotend', installed_at: '2026-11-01T10:00:00', hours_at_install: 100, install_act_id: null,
    downtime_record_id: null, removed_at: null, hours_at_removal: null, removal_code: null, removal_reason: null,
    hours_here: 12.5, hours_total: 312.5, same_place: false, ...extra,
  };
}

let historyUrls: URL[];

let actUrls: URL[];
let patches: { id: string; body: Record<string, unknown> }[];

beforeEach(() => {
  actUrls = [];
  patches = [];
  historyUrls = [];
  window.history.pushState({}, '', '/maintenance/spare-parts/items/5');
  server.use(
    http.get('/api/v1/spare-parts/items/5/stock', () => HttpResponse.json(stock)),
    http.get('/api/v1/spare-parts/acts', ({ request }) => {
      actUrls.push(new URL(request.url));
      return HttpResponse.json({ items: [], total: 0 });
    }),
    http.get('/api/v1/spare-parts/installations', ({ request }) => {
      historyUrls.push(new URL(request.url));
      return HttpResponse.json([
        installation(3, {}),
        installation(2, { printer_name: 'Beta', place: null, removed_at: '2026-10-30T10:00:00', removal_code: 'replaced', hours_here: 200 }),
        installation(1, { printer_name: 'Gamma', removed_at: '2026-09-01T10:00:00', removal_reason: 'cracked tip', hours_here: 100 }),
      ]);
    }),
    http.patch('/api/v1/spare-parts/instances/:id', async ({ params, request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      patches.push({ id: String(params.id), body });
      return HttpResponse.json({ id: Number(params.id), code: 'SI-0007', label: body.label, state: 'new' });
    }),
  );
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

function renderPage() {
  return render(
    <Routes>
      <Route path="/maintenance/spare-parts/items/:itemId" element={<SparePartItemPage />} />
    </Routes>,
  );
}

describe('SparePartItemPage', () => {
  it('shows what is left, its batches, its parts and asks for the item’s acts', async () => {
    renderPage();
    expect(await screen.findByRole('heading', { name: 'Nozzle Bambu 0.4' })).toBeInTheDocument();
    const header = screen.getByTestId('spare-part-item-header');
    expect(header).toHaveTextContent('B2');
    expect(header).toHaveTextContent('$120.00');
    const batch = screen.getByTestId('spare-part-batch-3');
    expect(batch).toHaveTextContent('Parts shop');
    expect(within(batch).getByRole('button', { name: 'SA-0042' })).toBeInTheDocument();
    const installed = screen.getByTestId('spare-part-instance-8');
    expect(installed).toHaveTextContent('Alpha');
    expect(installed).toHaveTextContent('left hotend');
    expect(installed).toHaveTextContent('312.5');
    await waitFor(() => expect(actUrls.at(-1)?.searchParams.get('item_id')).toBe('5'));
  });

  it('edits a part’s label in place', async () => {
    const user = userEvent.setup();
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-7');
    await user.click(within(row).getByRole('button', { name: 'Edit the label of SI-0007' }));
    const field = within(row).getByLabelText('Label of SI-0007');
    await user.type(field, 'spare for Alpha{Enter}');
    await waitFor(() => expect(patches).toEqual([{ id: '7', body: { label: 'spare for Alpha' } }]));
  });

  it('shows an accessory’s serial and values one of its parts', async () => {
    server.use(
      http.get('/api/v1/spare-parts/items/5/stock', () =>
        HttpResponse.json({
          ...stock,
          item: { ...nozzle, kind: 'accessory', wear_basis: 'prints', life_units: 300, depreciate_separately: true },
          instances: [instance(7, 'new', { serial: 'FLT-7' })],
        }),
      ),
      http.get('/api/v1/spare-parts/instances/7/valuation', () =>
        HttpResponse.json({
          instance_id: 7, code: 'SI-0007', basis: 'prints', usage: 0, price_to_carrier: false, pending_amount: null,
          standing: null, valuations: [],
        }),
      ),
    );
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-7');
    expect(row).toHaveTextContent('FLT-7');
    await userEvent.click(within(row).getByRole('button', { name: 'Valuation of SI-0007' }));

    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByRole('button', { name: 'Commission' })).toBeInTheDocument();
  });

  it('sets an accessory’s serial in place', async () => {
    server.use(
      http.get('/api/v1/spare-parts/items/5/stock', () =>
        HttpResponse.json({
          ...stock,
          item: { ...nozzle, kind: 'ams', wear_basis: 'grams', life_units: null, depreciate_separately: true },
          instances: [instance(7, 'new', { serial: null })],
        }),
      ),
    );
    const user = userEvent.setup();
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-7');
    await user.click(within(row).getByRole('button', { name: 'Edit the serial number of SI-0007' }));
    await user.type(within(row).getByLabelText('Serial number of SI-0007'), 'AMS-7{Enter}');
    await waitFor(() => expect(patches).toEqual([{ id: '7', body: { serial: 'AMS-7' } }]));
  });

  it('offers no serial on a part', async () => {
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-7');
    expect(within(row).queryByRole('button', { name: 'Edit the serial number of SI-0007' })).toBeNull();
  });

  it('places a part in an accessory where its accessory stands', async () => {
    server.use(
      http.get('/api/v1/spare-parts/items/5/stock', () =>
        HttpResponse.json({
          ...stock,
          instances: [
            instance(9, 'installed', { installation_id: 4, printer_id: 1, printer_name: 'Alpha', carrier_code: 'SI-0042' }),
          ],
        }),
      ),
    );
    renderPage();

    expect(await screen.findByTestId('spare-part-instance-9')).toHaveTextContent('Alpha · in SI-0042');
  });

  it('offers no valuation of a part whose group counts no life', async () => {
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-7');

    expect(within(row).queryByRole('button', { name: 'Valuation of SI-0007' })).toBeNull();
  });

  it('shows the item’s service life', async () => {
    renderPage();
    expect(await screen.findByText('Mean life: 812.5 h, 3 retired')).toBeInTheDocument();
  });

  it('says so when no part of it has worn out yet', async () => {
    server.use(
      http.get('/api/v1/spare-parts/items/5/stock', () =>
        HttpResponse.json({ ...stock, life: { retired: 0, mean_hours: null, on_printers: 1 } }),
      ),
    );
    renderPage();
    expect(await screen.findByText('No part of it has worn out yet')).toBeInTheDocument();
  });

  it('opens a part’s history: BamDude’s codes in the locale, a person’s reason as typed', async () => {
    const user = userEvent.setup();
    renderPage();
    const row = await screen.findByTestId('spare-part-instance-8');
    await user.click(within(row).getByRole('button', { name: 'History of SI-0008' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(within(dialog).getByTestId('installation-history-2')).toBeInTheDocument());
    expect(historyUrls[0].searchParams.get('instance_id')).toBe('8');
    expect(historyUrls[0].searchParams.get('current')).toBe('false');
    expect(within(dialog).getByTestId('installation-history-3')).toHaveTextContent('Alpha');
    expect(within(dialog).getByTestId('installation-history-3')).toHaveTextContent('On it now');
    expect(within(dialog).getByTestId('installation-history-2')).toHaveTextContent('Replaced');
    expect(within(dialog).getByTestId('installation-history-2')).toHaveTextContent('200');
    expect(within(dialog).getByTestId('installation-history-1')).toHaveTextContent('cracked tip');
  });
});
