import { describe, it, expect } from 'vitest';
import { screen, waitFor, fireEvent, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PrintersPage } from '../../pages/PrintersPage';

// A swap printer's plate changer (upstream #3575, G02 N14): counted and shown in Swap mode only;
// at 0 the card offers the reset, which always asks first.
function basePrinter(overrides: Record<string, unknown>) {
  return {
    id: 1, name: 'Synthetic Swap', ip_address: '192.0.2.1',
    serial_number: '01P00A000000001', access_code: '12345678', model: 'A1M',
    enabled: true, is_active: true, require_plate_clear: false, plate_detection_enabled: false,
    nozzle_diameter: 0.4, nozzle_type: 'stainless_steel', location: null,
    swap_mode_enabled: true, swap_profile: null,
    plate_capacity: 5, plates_remaining: 3, plate_changer_show_count: true,
    created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
    ...overrides,
  };
}

function mockPrinter(overrides: Record<string, unknown>) {
  const printer = basePrinter(overrides);
  const status = {
    connected: true, state: 'IDLE', awaiting_plate_clear: false, progress: 0,
    layer_num: 0, total_layers: 0, temperatures: { nozzle: 25, bed: 25, chamber: 25 },
    remaining_time: 0, filename: null, wifi_signal: -50, vt_tray: [],
  };
  const refills: number[] = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', () => HttpResponse.json({ 1: status })),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.post('/api/v1/printers/:id/refill-plates', ({ params }) => {
      refills.push(Number(params.id));
      printer.plates_remaining = printer.plate_capacity;
      return HttpResponse.json(printer);
    }),
  );
  return refills;
}

describe('the plate changer on the printer card', () => {
  it.each(['1', '2'])('size %s: shows the count of a swap printer', async (size) => {
    localStorage.setItem('printerCardSize', size);
    mockPrinter({});
    render(<PrintersPage />);
    await screen.findByText('Synthetic Swap');
    expect(await screen.findByRole('button', { name: 'Plates 3 / 5' })).toHaveTextContent('3/5');
    expect(screen.queryByRole('button', { name: 'Refilled / Emptied' })).not.toBeInTheDocument();
  });

  it('shows nothing outside Swap mode, whatever is stored', async () => {
    localStorage.setItem('printerCardSize', '2');
    mockPrinter({ swap_mode_enabled: false, plates_remaining: 0 });
    render(<PrintersPage />);
    await screen.findByText('Synthetic Swap');
    expect(screen.queryByText('0/5')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Refilled / Emptied' })).not.toBeInTheDocument();
  });

  it('hides a count the printer asks not to show, but never an empty changer', async () => {
    localStorage.setItem('printerCardSize', '2');
    mockPrinter({ plate_changer_show_count: false });
    const { unmount } = render(<PrintersPage />);
    await screen.findByText('Synthetic Swap');
    expect(screen.queryByText('3/5')).not.toBeInTheDocument();
    unmount();

    mockPrinter({ plate_changer_show_count: false, plates_remaining: 0 });
    render(<PrintersPage />);
    expect(await screen.findByRole('button', { name: 'Plate changer empty' })).toHaveTextContent('0/5');
  });

  it('reads a count the server could not book as empty, whatever count is stored (review r1 m4)', async () => {
    localStorage.setItem('printerCardSize', '2');
    mockPrinter({ plates_remaining: 3, plates_count_unknown: true });
    render(<PrintersPage />);
    await screen.findByText('Synthetic Swap');
    expect(await screen.findByRole('button', { name: 'Plate changer empty' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refilled / Emptied' })).toBeInTheDocument();
  });

  it.each(['1', '2'])('size %s: an empty changer is refilled only after the confirmation', async (size) => {
    localStorage.setItem('printerCardSize', size);
    const refills = mockPrinter({ plates_remaining: 0 });
    render(<PrintersPage />);
    await screen.findByText('Synthetic Swap');
    fireEvent.click(await screen.findByRole('button', { name: 'Refilled / Emptied' }));
    expect(refills).toEqual([]);

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Reset the plate changer count?')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Refilled / Emptied' }));

    await waitFor(() => expect(refills).toEqual([1]));
  });
});
