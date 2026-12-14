/**
 * "Unload all" on a direct rack's AMS 3H / 3P card (upstream #3531, #3737; Bambu Studio's
 * batch Unload).
 *
 * The button follows the status's `rack_unload_all` – the same verdict the route refuses
 * by: enabled when it names trays, disabled with the refusal in words otherwise. It asks
 * to confirm, then posts once.
 */
import { describe, it, expect } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { AmsType } from '../../utils/trayIds';

const mockPrinter = {
  id: 1,
  name: 'H3C',
  ip_address: '192.168.1.100',
  serial_number: '0948BB540200428',
  access_code: '12345678',
  model: 'H3C',
  enabled: true,
  nozzle_count: 1,
  nozzle_diameter: 0.4,
  nozzle_type: 'hardened_steel',
  location: 'Workshop',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

const tray = {
  tray_color: 'FF0000FF', tray_type: 'PLA', tray_sub_brands: 'PLA Basic', tray_id_name: 'A00-R0',
  tray_info_idx: 'GFA00', remain: 80, k: 0.02, cali_idx: null, tag_uid: null, tray_uuid: null,
  nozzle_temp_min: 190, nozzle_temp_max: 230, drying_temp: 55, drying_time: 8, state: 3,
};

const RACK_UNIT = {
  id: 32, humidity: 20, temp: 30, is_ams_ht: false, serial_number: 'N3H0', sw_ver: '00.00.00.01',
  module_type: 'n10a', ams_type: AmsType.ZMULTI_A, slot_count: 2,
  tray: [{ id: 0, ...tray }, { id: 1, ...tray }],
};

function makeStatus(unloadAll: { trays: number[]; refusal: string | null }) {
  return {
    connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25 },
    remaining_time: 0, filename: null, wifi_signal: -29, speed_level: 2, vt_tray: [],
    ams: [RACK_UNIT], direct_rack: true, rack_size: 2,
    rack_slot_actions: [], rack_unload_all: unloadAll, filament_change: null,
    ams_extruder_map: {}, fila_switch: null, ams_switch_inlet: {}, extruder_slots: {},
  };
}

function renderWith(unloadAll: { trays: number[]; refusal: string | null }) {
  const status = makeStatus(unloadAll);
  const posted: string[] = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, status])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.post('/api/v1/printers/:id/ams/unload-all', () => {
      posted.push('unload-all');
      return HttpResponse.json({ success: true, trays: unloadAll.trays });
    }),
  );
  render(<PrintersPage />);
  return posted;
}

describe('PrintersPage – Unload all on a direct rack', () => {
  it('asks to confirm, then unloads once', async () => {
    const posted = renderWith({ trays: [28, 29], refusal: null });
    const button = await screen.findByTestId('rack-unload-all', {}, { timeout: 5000 });
    expect(button).toBeEnabled();

    fireEvent.click(button);
    expect(await screen.findByText('Unload all hotends?')).toBeInTheDocument();
    expect(posted).toEqual([]);
    fireEvent.click(screen.getAllByRole('button', { name: 'Unload all' }).at(-1)!);

    await waitFor(() => expect(posted).toEqual(['unload-all']));
  });

  it('is disabled with the reason when nothing can be unloaded', async () => {
    renderWith({ trays: [], refusal: 'nothing_loaded' });
    const button = await screen.findByTestId('rack-unload-all', {}, { timeout: 5000 });

    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('data-hint', 'No hotend is loaded');
  });
});
