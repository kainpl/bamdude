/**
 * A person's name and link for an external input on the printer card (upstream #3874): the
 * header names the named inputs, the slot card opens the input's own page in a new tab without
 * handing it this page, and the pencil opens the editor.
 */
import { describe, it, expect } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PrintersPage } from '../../pages/PrintersPage';

const mockPrinter = {
  id: 1,
  name: 'H2D',
  ip_address: '192.168.1.100',
  serial_number: '0948BB540200427',
  access_code: '12345678',
  model: 'H2D',
  enabled: true,
  nozzle_count: 2,
  nozzle_diameter: 0.4,
  nozzle_type: 'hardened_steel',
  location: 'Workshop',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

const filled = {
  tray_color: 'FF0000FF', tray_type: 'PETG', tray_sub_brands: 'PETG HF', tray_id_name: '',
  tray_info_idx: 'GFG02', remain: 80, k: 0.02, cali_idx: null, tag_uid: null, tray_uuid: null, state: 3,
};
const blank = {
  tray_color: '', tray_type: '', tray_sub_brands: '', tray_id_name: '', tray_info_idx: '', remain: -1,
  k: null, cali_idx: null, tag_uid: null, tray_uuid: null, state: 9,
};

function renderWith(named: Record<number, { name: string | null; link: string | null }>) {
  const status = {
    connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 25, chamber: 25, nozzle_2: 25 },
    remaining_time: 0, filename: null, wifi_signal: -29, speed_level: 2,
    ams: [], vt_tray: [{ id: 254, ...blank }, { id: 255, ...filled }],
    rack_slot_actions: [], rack_unload_all: null, filament_change: null,
    ams_extruder_map: {}, fila_switch: null, ams_switch_inlet: {}, extruder_slots: {},
  };
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', () => HttpResponse.json({ 1: status })),
    http.get('/api/v1/printers/external-inputs/batch', () => HttpResponse.json({ 1: named })),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
  );
  render(<PrintersPage />);
}

describe('PrintersPage – a named external input', () => {
  it('names the named inputs in the External header', async () => {
    renderWith({ 1: { name: 'Dryer', link: null } });

    const header = await screen.findByTestId('external-header', {}, { timeout: 5000 });
    await waitFor(() => expect(header).toHaveTextContent('Ext · Ext-R: Dryer'));
  });

  it("opens the input's own page from its slot card, in a new tab", async () => {
    renderWith({ 1: { name: 'Dryer', link: 'http://192.168.1.40:8080/' } });

    await waitFor(() => expect(screen.getByTestId('external-header')).toHaveTextContent('Dryer'), { timeout: 5000 });
    const tile = (await screen.findAllByText('PETG'))[0];
    fireEvent.click(tile.closest('[data-ams-slot-trigger]')!);
    const link = await screen.findByTestId('external-input-open-link');
    expect(link).toHaveTextContent('Open Dryer');
    expect(link).toHaveAttribute('href', 'http://192.168.1.40:8080/');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('keeps a stored link a browser would run off the card', async () => {
    renderWith({ 1: { name: 'Dryer', link: 'javascript:alert(1)' } });

    await waitFor(() => expect(screen.getByTestId('external-header')).toHaveTextContent('Dryer'), { timeout: 5000 });
    const tile = (await screen.findAllByText('PETG'))[0];
    fireEvent.click(tile.closest('[data-ams-slot-trigger]')!);
    expect(await screen.findByTestId('filament-hover-card')).toBeInTheDocument();
    expect(screen.queryByTestId('external-input-open-link')).toBeNull();
  });

  it('opens the editor from the pencil', async () => {
    renderWith({});

    fireEvent.click(await screen.findByTestId('external-input-settings-edit', {}, { timeout: 5000 }));
    expect(await screen.findByText('External inputs')).toBeInTheDocument();
    expect(screen.getByTestId('external-input-settings-0')).toBeInTheDocument();
    expect(screen.getByTestId('external-input-settings-1')).toBeInTheDocument();
  });
});
