import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PrintersPage } from '../../pages/PrintersPage';
import { QueueNewPage } from '../../pages/QueueNewPage';
import { ArchivesPage } from '../../pages/ArchivesPage';
import { CameraTile } from '../../components/CameraTile';
import { printerSource } from '../../utils/cameraSource';
import type { QueuePreheat } from '../../api/client';

// A queue job heating its printer before it starts (upstream #3839, G02 N10): the printer card, the queue row
// and the Cam Wall show the stage from the printer's status, with no job name on the card and the wall; Start
// now ends it; a print whose wait ran out keeps a note on its archive card.

const JOB = 300;

function stage(overrides: Partial<QueuePreheat> = {}): QueuePreheat {
  return {
    queue_item_id: JOB,
    created_by_id: null,
    stage: 'preheat',
    bed_target: 60,
    chamber_target: 45,
    chamber_measured: true,
    started_at: '2026-12-14T09:00:00Z',
    wait_ends_at: '2026-12-14T09:15:00Z',
    soak_seconds: 300,
    soak_ends_at: null,
    timed_out: false,
    bed_reached: null,
    chamber_reached: null,
    ...overrides,
  };
}

function soaking(secondsLeft: number): QueuePreheat {
  return stage({ stage: 'soak', soak_ends_at: new Date(Date.now() + secondsLeft * 1000).toISOString() });
}

function statusWith(preheat: QueuePreheat | null, state = 'FINISH') {
  return {
    connected: true, state, awaiting_plate_clear: false, progress: 0, layer_num: 0, total_layers: 0,
    temperatures: { nozzle: 25, bed: 55, chamber: 30 }, remaining_time: 0, filename: null, wifi_signal: -50,
    vt_tray: [], queue_preheat: preheat,
  };
}

/** The farm's one printer and its status; returns the jobs Start now was pressed for. */
function serve(preheat: QueuePreheat | null, state = 'FINISH') {
  const printer = {
    id: 1, name: 'Synthetic H2D', ip_address: '192.0.2.1', serial_number: '0948AD000000001', access_code: '12345678',
    model: 'H2D', enabled: true, is_active: true, require_plate_clear: false, plate_detection_enabled: false,
    nozzle_diameter: 0.4, nozzle_type: 'stainless_steel', location: null,
    created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
  };
  const status = statusWith(preheat, state);
  const started: number[] = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/status/batch', () => HttpResponse.json({ 1: status })),
    http.post('/api/v1/queue/:id/start-now', ({ params }) => {
      started.push(Number(params.id));
      return HttpResponse.json({ message: 'Starting now' });
    }),
  );
  return started;
}

describe('the printer card', () => {
  afterEach(() => localStorage.removeItem('printerCardSize'));

  it.each([['1', 'compact-preheat'], ['2', 'card-preheat']])(
    'size %s: shows the heating with its temperatures, no job name, and Start now starts the job',
    async (size, block) => {
      localStorage.setItem('printerCardSize', size);
      server.use(http.get('/api/v1/queue/', () => HttpResponse.json([])));
      const started = serve(stage());
      render(<PrintersPage />);

      const shown = await screen.findByTestId(block);
      expect(screen.getAllByText('Preheating').length).toBeGreaterThan(0);
      expect(within(shown).getByTestId('preheat-temperatures')).toHaveTextContent('Bed 55 / 60 °C · Chamber 30 / 45 °C');

      fireEvent.click(within(shown).getByRole('button', { name: 'Stop waiting and start the job on the printer now' }));
      await waitFor(() => expect(started).toEqual([JOB]));
    },
  );

  it('counts the soak down', async () => {
    localStorage.setItem('printerCardSize', '2');
    server.use(http.get('/api/v1/queue/', () => HttpResponse.json([])));
    serve(soaking(125));
    render(<PrintersPage />);

    expect(await screen.findByText('Heat soak')).toBeInTheDocument();
    expect(screen.getByTestId('preheat-soak-left')).toHaveTextContent(/^2:0\d left$/);
  });

  it('says what fell short when the wait ran out', async () => {
    localStorage.setItem('printerCardSize', '2');
    server.use(http.get('/api/v1/queue/', () => HttpResponse.json([])));
    serve(stage({ stage: 'soak', soak_ends_at: null, timed_out: true, bed_reached: 60, chamber_reached: 41 }));
    render(<PrintersPage />);

    const shown = await screen.findByTestId('card-preheat');
    expect(shown).toHaveTextContent('Chamber reached 41 of 45 °C, starting anyway');
    expect(within(shown).queryByTestId('preheat-temperatures')).toBeNull();
  });

  it('shows no stage while the printer prints', async () => {
    localStorage.setItem('printerCardSize', '2');
    server.use(http.get('/api/v1/queue/', () => HttpResponse.json([])));
    serve(stage(), 'RUNNING');
    render(<PrintersPage />);

    await screen.findByText('Synthetic H2D');
    expect(screen.queryByTestId('card-preheat')).toBeNull();
  });
});

describe('the queue row', () => {
  const queue = {
    id: 1, printer_id: 1, printer_name: 'Synthetic H2D', printer_model: 'H2D', printer_tags: [], status: 'printing',
    is_paused: false, auto_distribute_eligible: true, last_activity_at: null, current_item_id: JOB, pending_count: 0,
    completed_count: 0, failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 1, created_at: '', updated_at: '',
  };
  const job = (id: number) => ({
    id, queue_id: 1, printer_id: 1, archive_id: null, library_file_id: id, library_file_name: `lamp-${id}.3mf`, position: 0,
    status: 'printing', print_time_seconds: 3600, scheduled_time: null, manual_start: false, waiting_reason: null,
    batch_id: null, origin: 'queue', created_at: '2026-12-14T00:00:00Z', created_by_id: null,
  });

  function serveQueue(rowId: number, preheat: QueuePreheat) {
    window.history.replaceState(null, '', '/queue');
    localStorage.setItem('queueNewPrefs', JSON.stringify({}));
    const started = serve(preheat);
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([queue])),
      http.get('/api/v1/queue/', ({ request }) => {
        const statuses = (new URL(request.url).searchParams.get('status') ?? 'pending').split(',');
        return HttpResponse.json(statuses.includes('printing') ? [job(rowId)] : []);
      }),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
    );
    return started;
  }

  it('names the job and shows its stage, temperatures and Start now', async () => {
    const started = serveQueue(JOB, stage());
    render(<QueueNewPage />);

    const line = await screen.findByTestId('queue-row-preheat-line');
    expect(screen.getAllByText('lamp-300.3mf').length).toBeGreaterThan(0);
    expect(within(line).getByTestId('preheat-temperatures')).toHaveTextContent('Bed 55 / 60 °C');
    fireEvent.click(within(line).getByRole('button', { name: 'Stop waiting and start the job on the printer now' }));
    await waitFor(() => expect(started).toEqual([JOB]));
  });

  it('shows nothing on another job of the printer', async () => {
    serveQueue(JOB + 1, stage());
    render(<QueueNewPage />);

    await screen.findAllByText('lamp-301.3mf');
    expect(screen.queryByTestId('queue-row-preheat-line')).toBeNull();
  });
});

describe('the Cam Wall tile', () => {
  async function tile(preheat: QueuePreheat | null, statusMode: 'full' | 'off' = 'full') {
    vi.spyOn(global, 'fetch').mockImplementation(async () => new Response('jpeg', { status: 200 }));
    render(
      <CameraTile
        source={printerSource(1)}
        name="Synthetic H2D"
        mode="paused"
        snapshotIntervalMs={5000}
        connected
        statusMode={statusMode}
        printerState="FINISH"
        queuePreheat={preheat}
      />,
    );
    await act(async () => {
      await Promise.resolve();
    });
  }

  afterEach(() => vi.restoreAllMocks());

  it('names the stage in place of the finished print, with the soak left', async () => {
    await tile(soaking(65));

    expect(screen.getByText('Heat soak')).toBeInTheDocument();
    expect(screen.queryByText('Finished')).toBeNull();
    expect(screen.getByTestId('camwall-soak-left')).toHaveTextContent(/^1:0\d left$/);
  });

  it('shows the heating as a routine chip, hidden with the overlays', async () => {
    await tile(stage(), 'off');

    expect(screen.queryByText('Preheating')).toBeNull();
    expect(screen.queryByTestId('camwall-soak-left')).toBeNull();
  });
});

describe('the archive card', () => {
  const archive = (id: number, extra: Record<string, unknown> = {}) => ({
    id, filename: `print-${id}.gcode.3mf`, file_path: `archive/1/print-${id}.gcode.3mf`, print_name: `print-${id}`,
    printer_id: null, status: 'completed', created_at: '2026-12-14T09:00:00Z', project_id: null, project_name: null,
    created_by_id: null, tags: '', defective_count: 0, outcome_unchecked: false, outcome_checked_at: null, ...extra,
  });

  it('keeps the note of a preheat that ran out of time', async () => {
    window.history.pushState({}, '', '/archives');
    const note = { kind: 'max_wait', waited_seconds: 900, bed: 60, bed_target: 60, chamber: 41, chamber_target: 45 };
    const data = [archive(1, { preheat_note: note }), archive(2)];
    server.use(
      http.get('/api/v1/archives/', () =>
        HttpResponse.json({ data, meta: { current_page: 1, per_page: 50, total: 2, last_page: 1 } })),
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/projects/', () => HttpResponse.json([])),
      http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
    );
    render(<ArchivesPage />);

    const card = (id: number) => document.querySelector(`[data-archive-id="${id}"]`) as HTMLElement;
    await waitFor(() => expect(card(2)).not.toBeNull());
    expect(within(card(1)).getByTestId('archive-preheat-note')).toHaveAttribute(
      'data-hint',
      'Preheat stopped waiting after 15 min: chamber 41 of 45 °C, started anyway',
    );
    expect(within(card(2)).queryByTestId('archive-preheat-note')).toBeNull();
  });
});
