/**
 * The slot's fill bar shows the assigned spool's own figure, 0 % included.
 *
 * Upstream's #676 rule let the tray's `remain` win over an inventory spool at
 * 0 %, so a used-up spool without an RFID tag — the AMS reports a placeholder
 * for it — showed full. Upstream narrowed the rule to RFID spools (#3738); for
 * us the assigned inventory is the only truth about what is left, so the rule
 * is gone: an assigned spool's figure is never replaced by the tray's counter.
 */
import { describe, it, expect } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockPrinter = {
  id: 1, name: 'Bench', ip_address: '192.168.1.100', serial_number: '0948BB540200427', access_code: '12345678',
  model: 'P1S', enabled: true, nozzle_count: 1, nozzle_diameter: 0.4, nozzle_type: 'hardened_steel',
  location: 'Workshop', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};

const loaded = {
  tray_color: 'FF0000FF', tray_type: 'PETG', tray_sub_brands: '', tray_id_name: '',
  tray_info_idx: 'GFG99', remain: 80, k: null, cali_idx: null, tag_uid: null, tray_uuid: null,
  nozzle_temp_min: 220, nozzle_temp_max: 260, state: 11, exists: true,
};
const empty = { tray_color: '', tray_type: '', tray_sub_brands: '', remain: -1, state: 9, exists: false };

const STATUS = {
  connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
  temperatures: { nozzle: 25, bed: 25, chamber: 25 },
  remaining_time: 0, filename: null, wifi_signal: -29, speed_level: 2, vt_tray: [],
  ams: [{
    id: 0, humidity: 20, temp: 30, is_ams_ht: false, serial_number: 'AMS0', sw_ver: '01.00.00.00', module_type: 'ams',
    tray: [{ id: 0, ...loaded }, { id: 1, ...empty }, { id: 2, ...empty }, { id: 3, ...empty }],
  }],
  ams_extruder_map: {}, fila_switch: null, ams_switch_inlet: {}, extruder_slots: {},
};

function renderCard(weightUsed: number) {
  const assignment = {
    id: 5, spool_id: 9, printer_id: 1, ams_id: 0, tray_id: 0,
    spool: { id: 9, material: 'PETG', brand: 'Acme', subtype: null, color_name: 'Red', rgba: 'FF0000FF', label_weight: 1000, weight_used: weightUsed },
  };
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(STATUS)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, STATUS])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: false, connected: false })),
    http.get('/api/v1/inventory/assignments', () => HttpResponse.json([assignment])),
  );
  render(<PrintersPage />);
}

/** The PETG slot's fill bar settles on `expected` once the inventory figure has arrived. */
async function expectFillWidth(expected: string) {
  const material = await screen.findByText('PETG', {}, { timeout: 5000 });
  const tile = material.parentElement as HTMLElement;
  await waitFor(() => {
    const bar = tile.querySelector('div[style*="width"]') as HTMLElement | null;
    expect(bar?.style.width).toBe(expected);
  }, { timeout: 5000 });
}

describe('PrintersPage – fill bar of an assigned spool', () => {
  it('shows an inventory spool at 0 % as 0 %, not the tray remain', async () => {
    renderCard(1000);
    await expectFillWidth('0%');
  });

  it('shows the inventory figure over the tray remain otherwise too', async () => {
    renderCard(750);
    await expectFillWidth('25%');
  });
});
