/**
 * Entering maintenance mode from a printer card asks for the cause of the
 * record it opened — only while extended maintenance is on.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PrintersPage } from '../../pages/PrintersPage';

const printer = {
  id: 1, name: 'Alpha', ip_address: '192.168.1.100', serial_number: '01P00A000000001', access_code: '12345678',
  model: 'P1S', enabled: true, is_active: true, nozzle_diameter: 0.4, nozzle_type: 'stainless_steel',
  location: 'Workshop', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};

const status = {
  connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
  temperatures: { nozzle: 25, bed: 25, chamber: 25 }, remaining_time: 0, filename: null,
  wifi_signal: -40, vt_tray: [], ams: [],
};

const causes = [
  { id: 3, cause_code: 'nozzle_clog', name: 'Clogged nozzle', category: 'hotend', planned: false, sort_order: 0, is_archived: false },
  { id: 4, cause_code: 'scheduled_maintenance', name: 'Scheduled maintenance', category: 'planned', planned: true, sort_order: 0, is_archived: false },
];

const openRecord = {
  id: 9, printer_id: 1, printer_name: 'Alpha', state: 'open', started_at: '2026-12-01T08:00:00', ended_at: null,
  auto_started_at: '2026-12-01T08:00:00', auto_ended_at: null, duration_seconds: null, hours_at_start: 10,
  hours_at_end: null, cause_id: null, cause_name: null, cause_category: null, description: null, not_downtime: false,
  opened_by: 'user', opened_by_user_id: 1, handled_by_user_id: 1, handled_by_chat_id: null, handled_by_name: 'admin',
  event_kinds: ['maintenance_mode'], created_at: '2026-12-01T08:00:00', updated_at: '2026-12-01T08:00:00',
};

let recordQueries: number;
let recordPatches: Record<string, unknown>[];

function setUp(moduleOn: boolean) {
  recordQueries = 0;
  recordPatches = [];
  server.use(
    http.get('/api/v1/settings/ui-preferences', () =>
      HttpResponse.json({ currency: 'USD', date_format: 'system', time_format: 'system', extended_maintenance_enabled: moduleOn })),
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, status])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.patch('/api/v1/printers/1', () => HttpResponse.json({ ...printer, is_active: false })),
    http.get('/api/v1/downtime/records', ({ request }) => {
      recordQueries += 1;
      const url = new URL(request.url);
      const mine = url.searchParams.get('printer_id') === '1' && url.searchParams.get('state') === 'open';
      return HttpResponse.json({ items: mine ? [openRecord] : [], total: mine ? 1 : 0 });
    }),
    http.get('/api/v1/downtime/causes', () => HttpResponse.json(causes)),
    http.patch('/api/v1/downtime/records/9', async ({ request }) => {
      recordPatches.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ ...openRecord, cause_id: 4, events: [], tasks: [], parts: [], photos: [], printer_model: 'P1S' });
    }),
  );
}

async function enterMaintenance() {
  const user = userEvent.setup();
  render(<PrintersPage />);
  await user.click(await screen.findByTestId('printer-menu-1'));
  await user.click(await screen.findByRole('menuitem', { name: /Enter maintenance mode/ }));
  return user;
}

beforeEach(() => {
  window.history.pushState({}, '', '/');
});

describe('PrintersPage – the cause of a maintenance stop', () => {
  it('asks for the cause of the record maintenance mode opened', async () => {
    setUp(true);
    const user = await enterMaintenance();
    const dialog = await screen.findByRole('dialog', { name: 'Why is Alpha stopped?' });
    await user.click(within(dialog).getByRole('button', { name: 'Scheduled maintenance' }));
    await waitFor(() => expect(recordPatches).toEqual([{ cause_id: 4 }]));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Why is Alpha stopped?' })).toBeNull());
  });

  it('closes on «Skip» and leaves the record without a cause', async () => {
    setUp(true);
    const user = await enterMaintenance();
    const dialog = await screen.findByRole('dialog', { name: 'Why is Alpha stopped?' });
    await user.click(within(dialog).getByRole('button', { name: 'Skip' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Why is Alpha stopped?' })).toBeNull());
    expect(recordPatches).toEqual([]);
  });

  it('does not ask while extended maintenance is off', async () => {
    setUp(false);
    await enterMaintenance();
    expect(await screen.findByText("Alpha is now in maintenance mode")).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Why is Alpha stopped?' })).toBeNull();
    expect(recordQueries).toBe(0);
  });
});
