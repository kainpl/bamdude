/**
 * The slot card's RFID tag actions (upstream #3658): link the tag of an
 * unassigned RFID slot to a spool already in the inventory, or move it from a
 * spool that got it by an automatic match. Built-in inventory only, once the
 * card knows which slots are taken, and only for a real tag.
 */
import { describe, it, expect } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockPrinter = {
  id: 1, name: 'Bench', ip_address: '192.168.1.100', serial_number: '0948BB540200427', access_code: '12345678',
  model: 'P1S', enabled: true, nozzle_count: 1, nozzle_diameter: 0.4, nozzle_type: 'hardened_steel',
  location: 'Workshop', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};

const tray = {
  tray_color: '179CB0FF', tray_type: 'PETG', tray_sub_brands: 'PETG HF', tray_id_name: 'G02-B0',
  tray_info_idx: 'GFG02', remain: 80, k: 0.02, cali_idx: null,
  nozzle_temp_min: 230, nozzle_temp_max: 260, drying_temp: 65, drying_time: 8, state: 11, exists: true,
};

const STATUS = {
  connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0,
  temperatures: { nozzle: 25, bed: 25, chamber: 25 },
  remaining_time: 0, filename: null, wifi_signal: -29, speed_level: 2, vt_tray: [],
  ams: [{
    id: 0, humidity: 20, temp: 30, is_ams_ht: false, serial_number: 'AMS0', sw_ver: '01.00.00.00', module_type: 'ams',
    tray: [
      // A Bambu Lab tag, no spool assigned: link it.
      { id: 0, ...tray, tag_uid: 'AABBCCDD11223344', tray_uuid: 'AABBCCDDEEFF4011AABBCCDDEEFF0011' },
      // No tag at all (the zero identifiers the AMS reports): nothing to link.
      { id: 1, ...tray, tag_uid: '0000000000000000', tray_uuid: '0'.repeat(32) },
      // Tagged, its spool linked by an automatic match: move it.
      { id: 2, ...tray, tag_uid: 'CCDDEEFF00112233', tray_uuid: 'CCDDEEFF00114011AABBCCDDEEFF0022' },
      // Tagged, its spool linked by a person: no move offered.
      { id: 3, ...tray, tag_uid: 'DDEEFF0011223344', tray_uuid: 'DDEEFF0011224011AABBCCDDEEFF0033' },
    ],
  }],
  ams_extruder_map: {}, fila_switch: null, ams_switch_inlet: {}, extruder_slots: {},
};

const spool = (id: number, data_origin: string) => ({
  id, material: 'PETG', brand: 'Bambu Lab', subtype: 'HF', color_name: 'Teal', rgba: '179CB0FF',
  label_weight: 1000, weight_used: 0, data_origin,
});
const ASSIGNMENTS = [
  { id: 5, spool_id: 61, printer_id: 1, ams_id: 0, tray_id: 2, spool: spool(61, 'rfid_linked') },
  { id: 6, spool_id: 62, printer_id: 1, ams_id: 0, tray_id: 3, spool: spool(62, 'manual') },
];

function renderCard({ spoolman = false, assignments = Promise.resolve() }: { spoolman?: boolean; assignments?: Promise<void> } = {}) {
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinter])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(STATUS)),
    http.get('/api/v1/printers/status/batch', ({ request }) =>
      HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, STATUS])))),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.get('/api/v1/spoolman/status', () => HttpResponse.json({ enabled: spoolman, connected: spoolman })),
    http.get('/api/v1/inventory/assignments', async () => { await assignments; return HttpResponse.json(ASSIGNMENTS); }),
  );
  render(<PrintersPage />);
}

async function hoverSlot(index: number) {
  await screen.findByText('AMS-A', {}, { timeout: 5000 });
  const slots = await waitFor(() => {
    const found = Array.from(document.querySelectorAll<HTMLElement>('[aria-haspopup="dialog"][aria-expanded]'))
      .filter((el) => !el.querySelector('[data-testid="empty-slot"]'));
    expect(found.length).toBeGreaterThanOrEqual(4);
    return found;
  });
  fireEvent(slots[index], Object.assign(new MouseEvent('pointerover', { bubbles: true, relatedTarget: document.body }), { pointerType: 'mouse' }));
  return within(await screen.findByTestId('filament-hover-card'));
}

describe('PrintersPage – RFID tag actions on a slot (upstream #3658)', () => {
  it('links the tag of an unassigned RFID slot, once the slot rows are in', async () => {
    let release!: () => void;
    renderCard({ assignments: new Promise<void>((resolve) => { release = resolve; }) });

    const card = await hoverSlot(0);
    expect(card.queryByRole('button', { name: 'Link to existing spool…' })).toBeNull();
    release();
    fireEvent.click(await card.findByRole('button', { name: 'Link to existing spool…' }));

    const dialog = await screen.findByRole('dialog', { name: 'Link tag to a spool' });
    expect(within(dialog).getByText(/Bench • AMS-A Slot 1/)).toBeInTheDocument();
  });

  it('keeps the plain assignment for a slot without a real tag', async () => {
    renderCard();
    const card = await hoverSlot(1);
    expect(await card.findByRole('button', { name: 'Assign Spool' })).toBeInTheDocument();
    expect(card.queryByRole('button', { name: 'Link to existing spool…' })).toBeNull();
  });

  it('moves the tag of an automatically linked spool', async () => {
    renderCard();
    const card = await hoverSlot(2);
    fireEvent.click(await card.findByRole('button', { name: 'Wrong spool? Move tag…' }));

    const dialog = await screen.findByRole('dialog', { name: 'Move tag to another spool' });
    expect(within(dialog).getByText(/stays with #61/)).toBeInTheDocument();
  });

  it('offers no move for a spool a person linked', async () => {
    renderCard();
    const card = await hoverSlot(3);
    await card.findByText('#62');
    expect(card.queryByRole('button', { name: 'Wrong spool? Move tag…' })).toBeNull();
  });

  it('offers neither in Spoolman mode', async () => {
    renderCard({ spoolman: true });
    const card = await hoverSlot(0);
    await waitFor(() => expect(card.queryByText(/Link to existing spool/)).toBeNull());
    expect(card.queryByRole('button', { name: 'Wrong spool? Move tag…' })).toBeNull();
  });
});
