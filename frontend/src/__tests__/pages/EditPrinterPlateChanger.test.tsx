import { describe, it, expect } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { EditPrinterModal } from '../../pages/PrintersPage';
import type { Printer } from '../../api/client';

// A swap printer's plate changer (upstream #3575, G02 N14): its capacity is set under Swap mode, and a save
// sends it only when it changed, so a rename never resets the count.
const printer = {
  id: 79, name: 'Synthetic Swap', model: 'A1M', nozzle_count: 1, is_active: true, tags: [], tag_ids: [],
  serial_number: 'SYNTHETIC79', ip_address: '192.0.2.79', dispatch_priority: null,
  swap_mode_enabled: true, swap_profile: 'synthetic', require_plate_clear: false,
  plate_capacity: null, plates_remaining: null, plate_changer_show_count: true,
} as unknown as Printer;

function capturePatches() {
  const patches: Record<string, unknown>[] = [];
  server.use(
    http.get('/api/v1/macros/swap-profiles', () =>
      HttpResponse.json([{ id: 'synthetic', label: 'Synthetic swap', description: '', models: ['A1M'] }])),
    http.post('/api/v1/printers/diagnostic', () => HttpResponse.json({ checks: [] })),
    http.get('/api/v1/inventory/spools/auto-stock-groups', () => HttpResponse.json([])),
    http.patch('/api/v1/printers/79', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      patches.push(body);
      return HttpResponse.json({ ...printer, ...body });
    }),
  );
  return patches;
}

async function save(start: Printer, typed: string | null) {
  const patches = capturePatches();
  render(<EditPrinterModal printer={start} onClose={() => {}} />);
  const field = await screen.findByLabelText('Plate changer capacity');
  if (typed !== null) {
    await userEvent.clear(field);
    if (typed !== '') await userEvent.type(field, typed);
  }
  await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
  await waitFor(() => expect(patches).toHaveLength(1));
  return patches[0];
}

describe('Edit Printer – plate changer', () => {
  it('a capacity turns counting on', async () => {
    expect((await save(printer, '12')).plate_capacity).toBe(12);
  });

  it('an unchanged capacity is not sent', async () => {
    const body = await save({ ...printer, plate_capacity: 8, plates_remaining: 2 } as Printer, null);
    expect(body).not.toHaveProperty('plate_capacity');
    expect(body).not.toHaveProperty('plates_remaining');
  });

  it('empty or 0 turns counting off', async () => {
    const counting = { ...printer, plate_capacity: 8, plates_remaining: 2 } as Printer;
    expect((await save(counting, '')).plate_capacity).toBeNull();
  });

  it('is not offered outside Swap mode', async () => {
    capturePatches();
    render(<EditPrinterModal printer={{ ...printer, swap_mode_enabled: false } as Printer} onClose={() => {}} />);
    await screen.findByRole('button', { name: 'Save Changes' });
    expect(screen.queryByLabelText('Plate changer capacity')).not.toBeInTheDocument();
  });
});
