/**
 * The printer card before its first status arrives (upstream #3570): neither Connected nor
 * Offline, and no Run diagnostic until the printer is known to be offline. And the
 * "Next available" time never wraps mid-value at phone width (upstream #3663).
 */
import { describe, it, expect } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { render, queryByHint, findByHint } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { server } from '../mocks/server';

const printer = {
  id: 1, name: 'Workshop X1C', ip_address: '192.0.2.10', serial_number: '00M00A000000001', access_code: '12345678',
  model: 'X1C', enabled: true, is_active: true, nozzle_diameter: 0.4, nozzle_type: 'hardened_steel',
  location: 'Workshop', auto_archive: true,
  created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
};

const offline = {
  connected: false, state: null, progress: 0, layer_num: 0, total_layers: 0, temperatures: {},
  remaining_time: 0, filename: null, ams: [], vt_tray: [],
};

type StatusReply = () => Promise<Response> | Response;

function renderWith(size: '1' | '3', reply: StatusReply) {
  localStorage.setItem('printerCardSize', size);
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', reply),
    http.get('/api/v1/printers/status/batch', reply),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
  );
  render(<PrintersPage />);
}

const never: StatusReply = async () => {
  await delay('infinite');
  return HttpResponse.json(offline);
};
const fails: StatusReply = () => HttpResponse.json({ detail: 'boom' }, { status: 500 });
const reportsOffline: StatusReply = () => HttpResponse.json(offline);

const badge = () => screen.findByTestId('printer-connection-badge', undefined, { timeout: 5000 });

describe('PrintersPage – the connection before the first status (upstream #3570)', () => {
  it('shows a neutral Checking badge and no diagnostic while the status loads', async () => {
    renderWith('3', never);
    expect(await badge()).toHaveAttribute('data-connection', 'pending');
    expect(screen.getByTestId('printer-connection-badge')).toHaveTextContent('Checking…');
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
    expect(queryByHint('Run diagnostic')).not.toBeInTheDocument();
  });

  it('says the status is unavailable when the request fails, without a diagnostic', async () => {
    renderWith('3', fails);
    await waitFor(async () => expect(await badge()).toHaveAttribute('data-connection', 'unavailable'), { timeout: 10000 });
    expect(screen.getByTestId('printer-connection-badge')).toHaveTextContent('Status unavailable');
    expect(queryByHint('Run diagnostic')).not.toBeInTheDocument();
  });

  it('shows Offline and offers the diagnostic once the printer reports offline', async () => {
    renderWith('3', reportsOffline);
    await waitFor(async () => expect(await badge()).toHaveAttribute('data-connection', 'offline'), { timeout: 5000 });
    expect(screen.getByTestId('printer-connection-badge')).toHaveTextContent('Offline');
    expect(await findByHint('Run diagnostic')).toBeInTheDocument();
  });

  it('says Checking on the compact card, not a red Offline', async () => {
    renderWith('1', never);
    const word = await screen.findByText('Checking…', undefined, { timeout: 5000 });
    expect(word.className).toContain('text-bambu-gray');
    expect(word.className).not.toContain('text-red-400');
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });
});

describe('PrintersPage – the next-available time at phone width (upstream #3663)', () => {
  it('keeps the percentage and the time on one line', async () => {
    const running = {
      connected: true, state: 'RUNNING', progress: 47, layer_num: 150, total_layers: 494,
      temperatures: { nozzle: 220, bed: 40, chamber: 26 }, remaining_time: 306, filename: 'part.gcode',
      wifi_signal: -42, speed_level: 2, vt_tray: [], ams: [],
    };
    renderWith('3', () => HttpResponse.json(running));
    const time = await screen.findByText('(5h 6m)', undefined, { timeout: 5000 });
    const percent = time.previousElementSibling;
    const bar = percent?.previousElementSibling ?? null;
    const classes = (el: Element | null) => (el?.className ?? '').split(/\s+/);
    for (const span of [time, percent]) {
      expect(classes(span)).toEqual(expect.arrayContaining(['shrink-0', 'whitespace-nowrap']));
    }
    // The bar takes what is left instead of the full width.
    expect(classes(bar)).toEqual(expect.arrayContaining(['flex-1', 'min-w-0']));
    expect(classes(bar)).not.toContain('w-full');
  });
});
