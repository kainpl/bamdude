/**
 * A direct rack's physically empty AMS 3H / 3P slot shows its hotend's external input
 * (upstream #3927, Bambu Studio's device page): a spool drying in the slot, not fed in, is
 * reported on the input. The slot shows the input's spool marked Ext, and every action on
 * it is the input's; a loaded slot, or one holding a spool it cannot read, stays as it is.
 */
import { describe, it, expect } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render, getByHint } from '../utils';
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

const filled = {
  tray_color: 'FF0000FF', tray_type: 'PLA', tray_sub_brands: 'PLA Basic', tray_id_name: 'A00-R0',
  tray_info_idx: 'GFA00', remain: 80, k: 0.02, cali_idx: null, tag_uid: null, tray_uuid: null,
  nozzle_temp_min: 190, nozzle_temp_max: 230, drying_temp: 55, drying_time: 8, state: 3,
};
const blank = {
  tray_color: '', tray_type: '', tray_sub_brands: '', tray_id_name: '', tray_info_idx: '', remain: -1,
  k: null, cali_idx: null, tag_uid: null, tray_uuid: null, state: 9,
};

// Slot 1 (tray 28) feeds PrintTool 1 with Ext-1 (255); slot 2 (tray 29) PrintTool 2 with Ext-2 (254).
function rackUnit(slot2: Record<string, unknown>) {
  return {
    id: 32, humidity: 20, temp: 30, is_ams_ht: false, serial_number: 'N3H0', sw_ver: '00.00.00.01',
    module_type: 'n10a', ams_type: AmsType.ZMULTI_A, slot_count: 2,
    tray: [{ id: 0, ...filled }, { id: 1, ...slot2 }],
  };
}

function renderWith(slot2: Record<string, unknown>, ext1: Record<string, unknown>, ext2: Record<string, unknown>) {
  const status = {
    connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25 },
    remaining_time: 0, filename: null, wifi_signal: -29, speed_level: 2,
    ams: [rackUnit(slot2)], direct_rack: true, rack_size: 2,
    vt_tray: [{ id: 255, ...ext1 }, { id: 254, ...ext2 }],
    rack_slot_actions: [], rack_unload_all: null, filament_change: null,
    ams_extruder_map: {}, fila_switch: null, ams_switch_inlet: {}, extruder_slots: {},
  };
  const posted: string[] = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, status])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.post('/api/v1/printers/:id/ams/unload', ({ request }) => {
      posted.push(`unload${new URL(request.url).search}`);
      return HttpResponse.json({ success: true });
    }),
  );
  render(<PrintersPage />);
  return posted;
}

describe('PrintersPage – an empty rack slot shows its external input', () => {
  it("shows the input's spool on the empty slot, marked Ext", async () => {
    renderWith({ ...blank, exists: false }, blank, { ...filled, tray_type: 'TPU', tray_color: '0178BFFF' });

    const onSlot = await screen.findByTestId('rack-slot-external', {}, { timeout: 5000 });
    expect(onSlot).toHaveTextContent('TPU');
    expect(onSlot).toHaveTextContent('2');
    const marker = within(onSlot).getByTestId('rack-slot-external-marker');
    expect(marker).toHaveTextContent('Ext');
    expect(marker).toHaveAttribute('data-hint', 'Fed from its external input Ext-2, not through the AMS');
  });

  it('acts on the input from the slot, with one menu open', async () => {
    const posted = renderWith({ ...blank, exists: false }, blank, { ...filled, tray_type: 'TPU' });

    const onSlot = await screen.findByTestId('rack-slot-external', {}, { timeout: 5000 });
    fireEvent.click(getByHint('Slot options', onSlot));
    // Only the rack slot's menu opens, not the External card's tile of the same input.
    expect(screen.getAllByRole('button', { name: /Unload filament/ })).toHaveLength(1);
    fireEvent.click(within(onSlot).getByRole('button', { name: /Unload filament/ }));

    await waitFor(() => expect(posted).toEqual(['unload?tray_id=254']));
  });

  it('leaves a loaded slot as it is', async () => {
    renderWith(filled, { ...filled, tray_type: 'PETG' }, { ...filled, tray_type: 'TPU' });

    expect(await screen.findAllByText('PETG', {}, { timeout: 5000 })).toHaveLength(1);
    expect(screen.queryByTestId('rack-slot-external')).toBeNull();
  });

  it('leaves a slot holding a spool it cannot read as "?"', async () => {
    renderWith({ ...blank, state: 11, exists: true }, blank, { ...filled, tray_type: 'TPU' });

    expect(await screen.findAllByText('TPU', {}, { timeout: 5000 })).toHaveLength(1);
    expect(screen.queryByTestId('rack-slot-external')).toBeNull();
  });

  it('shows nothing extra while the input is empty too', async () => {
    renderWith({ ...blank, exists: false }, blank, blank);

    expect(await screen.findAllByText('PLA', {}, { timeout: 5000 })).toHaveLength(1);
    await waitFor(() => expect(screen.queryByTestId('rack-slot-external')).toBeNull());
  });
});
