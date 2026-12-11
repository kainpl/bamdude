/**
 * What a Queue page row says about its job: the job's own name, never the printer's while it has one,
 * and every colour its plate prints with (owner's reports, 2026-12-11 and 2026-12-12).
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, findAllByHint, queryAllByHint } from '../utils';
import { server } from '../mocks/server';
import { QueueNewPage } from '../../pages/QueueNewPage';

const queue = (id: number, name: string) => ({
  id, printer_id: id, printer_name: name, printer_model: 'P1S', printer_tags: [], status: 'idle', is_paused: false,
  auto_distribute_eligible: true, last_activity_at: null, current_item_id: null, pending_count: 0, completed_count: 0,
  failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 0, created_at: '', updated_at: '',
});

const job = (id: number, name: string, extra: Record<string, unknown> = {}) => ({
  id, queue_id: 2, printer_id: 2, archive_id: null, library_file_id: id, library_file_name: name, position: id,
  status: 'pending', print_time_seconds: 3600, scheduled_time: null, manual_start: false, waiting_reason: null,
  batch_id: null, origin: 'queue', created_at: '2026-12-06T00:00:00Z', created_by_id: null, ...extra,
});

let statusServed = 0;

function serve(rows: Record<string, unknown[]>, live: Record<string, unknown>) {
  statusServed = 0;
  server.use(
    http.get('/api/v1/queues/', () => HttpResponse.json([queue(2, 'P1S')])),
    http.get('/api/v1/queue/', ({ request }) => {
      const statuses = (new URL(request.url).searchParams.get('status') ?? 'pending').split(',');
      return HttpResponse.json(statuses.flatMap((status) => rows[status] ?? []));
    }),
    http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
    http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
    http.get('/api/v1/printers/2/status', () => {
      statusServed += 1;
      return HttpResponse.json(live);
    }),
  );
}

beforeEach(() => {
  localStorage.setItem('queueNewPrefs', JSON.stringify({}));
  window.history.replaceState(null, '', '/queue?view=printer');
});

describe('a print being sent to its printer', () => {
  // The printer still reports the job it ran last until the new one starts.
  const idle = { connected: true, state: 'FINISH', subtask_name: 'Cube', current_print: 'Cube', progress: 100 };

  it('is named by its own job, not by the job the printer ran before', async () => {
    serve({ printing: [job(30, 'LTS Respooler (V4).gcode.3mf', { status: 'printing', plate_id: 1 })] }, idle);
    render(<QueueNewPage />);
    await screen.findByText('LTS Respooler (V4).gcode.3mf');
    // The printer's status arrives too: it still must not rename the row.
    await waitFor(() => expect(statusServed).toBeGreaterThan(0));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.queryByText('Cube')).toBeNull();
    expect(screen.getByText('LTS Respooler (V4).gcode.3mf')).toBeInTheDocument();
  });

});

describe('a print the printer runs', () => {
  // The printer reports the name of the file it was sent; the live push names the print's archive.
  // The row keeps one name, its archive's, whichever of the two arrived last (owner's report, 2026-12-12).
  const running = {
    connected: true, state: 'RUNNING', subtask_name: 'LTS_Respooler_(V4)', current_print: 'LTS_Respooler_(V4)',
    progress: 5, remaining_time: 120,
  };

  it('keeps the name of its archive, not the file name the printer reports', async () => {
    serve({
      printing: [job(30, 'LTS Respooler (V4).gcode.3mf', {
        status: 'printing', plate_id: 1, archive_id: 7, archive_name: 'LTS Respooler - Motorized Filament Winder',
      })],
    }, running);
    render(<QueueNewPage />);
    await screen.findByText('LTS Respooler - Motorized Filament Winder');
    await waitFor(() => expect(statusServed).toBeGreaterThan(0));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.queryByText('LTS_Respooler_(V4)')).toBeNull();
    expect(screen.getByText('LTS Respooler - Motorized Filament Winder')).toBeInTheDocument();
  });

  it('takes the printer’s name only when the row has none of its own', async () => {
    serve({ printing: [job(30, '', { status: 'printing', plate_id: 1, library_file_id: null })] }, running);
    render(<QueueNewPage />);
    expect(await screen.findByText('LTS_Respooler_(V4)')).toBeInTheDocument();
    expect(screen.queryByText('#30')).toBeNull();
  });
});

describe('a queued row’s filament', () => {
  const idle = { connected: true, state: 'IDLE' };

  it('shows one dot for every colour its plate prints with', async () => {
    serve({ pending: [job(31, 'two-colour.3mf', { filament_type: 'PLA, PETG', filament_color: '#FFFFFF,#FF0000' })] }, idle);
    render(<QueueNewPage />);
    await screen.findByText('two-colour.3mf');
    const dots = await findAllByHint(/^#[0-9A-F]{6}$/);
    expect(dots.map((dot) => dot.dataset.hint)).toEqual(['#FFFFFF', '#FF0000']);
    expect(screen.getByText('PLA, PETG')).toBeInTheDocument();
  });

  it('shows a single colour as one dot, and none for a colour it cannot read', async () => {
    serve({
      pending: [
        job(32, 'grey.3mf', { filament_type: 'PLA', filament_color: '#808080' }),
        job(33, 'unknown.3mf', { filament_type: 'PLA', filament_color: 'not-a-colour' }),
      ],
    }, idle);
    render(<QueueNewPage />);
    await screen.findByText('unknown.3mf');
    expect(queryAllByHint(/^#[0-9A-F]{6}$/).map((dot) => dot.dataset.hint)).toEqual(['#808080']);
  });
});
