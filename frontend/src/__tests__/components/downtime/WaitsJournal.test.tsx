/**
 * The waits journal: a server-paged list of the pauses that were no incident. The reason is the
 * locale's, an open wait's duration runs, a bound BamDude did not see is marked, and a person
 * with the update right marks a wait «not counted» and writes its note.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render, getByHint } from '../../utils';
import { server } from '../../mocks/server';
import { WaitsJournal } from '../../../components/downtime/WaitsJournal';
import type { DowntimeWait } from '../../../api/client';

function wait(id: number, over: Partial<DowntimeWait> = {}): DowntimeWait {
  return {
    id,
    printer_id: 1,
    printer_name: 'Alpha',
    reason: 'filament_runout',
    hms_code: null,
    hms_text: null,
    started_at: '2026-12-01T08:00:00',
    ended_at: '2026-12-01T09:30:00',
    duration_seconds: 5400,
    start_approximate: false,
    end_approximate: false,
    not_counted: false,
    note: null,
    archive_id: null,
    print_name: null,
    ...over,
  };
}

const printers = [
  { id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false },
  { id: 2, name: 'Beta', model: 'X1C', is_active: true, archived: false },
];

let urls: URL[];
let patches: unknown[];
let items: DowntimeWait[];
let total: number;

beforeEach(() => {
  urls = [];
  patches = [];
  items = [wait(1)];
  total = 1;
  server.use(
    http.get('/api/v1/downtime/waits', ({ request }) => {
      urls.push(new URL(request.url));
      return HttpResponse.json({ items, total });
    }),
    http.patch('/api/v1/downtime/waits/:id', async ({ request, params }) => {
      const body = await request.json();
      patches.push(body);
      return HttpResponse.json({ ...items[0], id: Number(params.id), ...(body as object) });
    }),
    http.get('/api/v1/printers/', () => HttpResponse.json(printers)),
  );
});

function asReader() {
  server.use(
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id: 2,
        username: 'viewer',
        role: 'user',
        is_active: true,
        is_admin: false,
        groups: [{ id: 2, name: 'Viewers' }],
        permissions: ['maintenance:read'],
        created_at: '2024-01-01T00:00:00Z',
      }),
    ),
  );
}

describe('WaitsJournal', () => {
  it('names the reason through the locale', async () => {
    items = [wait(1), wait(2, { reason: 'plate_not_cleared', hms_code: null })];
    render(<WaitsJournal />);
    expect(within(await screen.findByTestId('downtime-wait-row-1')).getByText('Filament ran out')).toBeInTheDocument();
    expect(within(screen.getByTestId('downtime-wait-row-2')).getByText('Plate not cleared')).toBeInTheDocument();
  });

  it('shows the server’s duration for a closed wait and a running one for an open wait', async () => {
    const started = new Date(Date.now() - 5 * 60_000).toISOString().replace('Z', '');
    items = [wait(1), wait(2, { started_at: started, ended_at: null, duration_seconds: null })];
    render(<WaitsJournal />);
    expect(within(await screen.findByTestId('downtime-wait-row-1')).getByText('1h 30m')).toBeInTheDocument();
    expect(within(screen.getByTestId('downtime-wait-row-2')).getByText('5m')).toBeInTheDocument();
  });

  it('marks a bound BamDude did not see', async () => {
    items = [wait(1, { start_approximate: true })];
    render(<WaitsJournal />);
    const row = await screen.findByTestId('downtime-wait-row-1');
    expect(getByHint('BamDude was not watching then: this time is its estimate', row)).toHaveTextContent('~');
  });

  it('names a wait for the farm’s startup pause', async () => {
    items = [wait(1, { reason: 'farm_startup_hold' })];
    render(<WaitsJournal />);
    const row = await screen.findByTestId('downtime-wait-row-1');
    expect(within(row).getByText('New starts paused after restart')).toBeInTheDocument();
  });

  it('dims a wait not counted and says so', async () => {
    items = [wait(1, { not_counted: true })];
    render(<WaitsJournal />);
    expect(within(await screen.findByTestId('downtime-wait-row-1')).getByText('Not counted')).toBeInTheDocument();
  });

  it('sends a chosen reason and goes back to the first page', async () => {
    const user = userEvent.setup();
    render(<WaitsJournal />);
    await screen.findByTestId('downtime-wait-row-1');
    await user.selectOptions(screen.getByLabelText('Reason'), 'door_open');
    await waitFor(() => {
      const last = urls[urls.length - 1];
      expect(last.searchParams.get('reason')).toBe('door_open');
      expect(last.searchParams.get('offset')).toBe('0');
    });
  });

  it('counts one wait in the singular', async () => {
    render(<WaitsJournal />);
    await screen.findByTestId('downtime-wait-row-1');
    expect(screen.getByText('1 wait')).toBeInTheDocument();
  });

  it('asks the server for the next page', async () => {
    const user = userEvent.setup();
    total = 120;
    render(<WaitsJournal />);
    await screen.findByTestId('downtime-wait-row-1');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => expect(urls[urls.length - 1].searchParams.get('offset')).toBe('50'));
    expect(urls[urls.length - 1].searchParams.get('limit')).toBe('50');
  });

  it('saves «not counted» and the note from the edit dialog', async () => {
    const user = userEvent.setup();
    render(<WaitsJournal />);
    await screen.findByTestId('downtime-wait-row-1');
    await user.click(await screen.findByRole('button', { name: 'Edit the wait of Alpha' }));
    await user.click(screen.getByRole('checkbox', { name: 'Not counted' }));
    await user.type(screen.getByLabelText('Note'), 'fan');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches).toEqual([{ not_counted: true, note: 'fan' }]));
  });

  it('offers no edit without the update right', async () => {
    asReader();
    render(<WaitsJournal />);
    await screen.findByTestId('downtime-wait-row-1');
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Edit the wait of Alpha' })).not.toBeInTheDocument());
  });
});
