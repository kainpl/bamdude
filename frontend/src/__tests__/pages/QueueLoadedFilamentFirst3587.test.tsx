/**
 * Loaded filament first (upstream #3587, G02 N12): a printer queue's job short of filament waits while the jobs
 * behind it run. Its row offers Print anyway when its spool is short; the setting and its maximum wait sit in the
 * Queue card of Settings → Printing.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render, findByHint, getByHint } from '../utils';
import { QueueNewPage } from '../../pages/QueueNewPage';
import { SettingsPage } from '../../pages/SettingsPage';
import { server } from '../mocks/server';

const HINT = 'Print anyway – the spool is short, the job starts when its turn comes';

describe('a row waiting for filament', () => {
  const queue = {
    id: 1, printer_id: 1, printer_name: 'Synthetic P1S', printer_model: 'P1S', printer_tags: [], status: 'idle',
    is_paused: false, auto_distribute_eligible: true, last_activity_at: null, current_item_id: null, pending_count: 2,
    completed_count: 0, failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 2, created_at: '', updated_at: '',
  };
  const job = (id: number, code: string, reason: string) => ({
    id, queue_id: 1, printer_id: 1, archive_id: null, library_file_id: id, library_file_name: `bracket-${id}.3mf`,
    position: id, status: 'pending', print_time_seconds: 3600, scheduled_time: null, manual_start: false,
    waiting_reason: reason, waiting_reason_code: code, batch_id: null, origin: 'queue',
    created_at: '2026-12-14T00:00:00Z', created_by_id: null,
  });

  function serveQueue(rows: ReturnType<typeof job>[]) {
    window.history.replaceState(null, '', '/queue');
    localStorage.setItem('queueNewPrefs', JSON.stringify({}));
    const posted: number[] = [];
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([queue])),
      http.get('/api/v1/queue/', ({ request }) => {
        const statuses = (new URL(request.url).searchParams.get('status') ?? 'pending').split(',');
        return HttpResponse.json(statuses.includes('pending') ? rows : []);
      }),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: rows.length, groups: [] })),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
      http.post('/api/v1/queue/:id/print-anyway', ({ params }) => {
        posted.push(Number(params.id));
        return HttpResponse.json({ message: 'Printing anyway', item_id: Number(params.id) });
      }),
    );
    return posted;
  }

  it('offers Print anyway for a short spool and sends it', async () => {
    const posted = serveQueue([
      job(41, 'filament_short', 'Waiting for filament: PLA in A2 (12 g left, needs 40 g) · priority in 30 h'),
    ]);
    render(<QueueNewPage />);

    fireEvent.click(await findByHint(HINT));
    await waitFor(() => expect(posted).toEqual([41]));
  });

  it('offers nothing to a job waiting for its filament to be loaded', async () => {
    serveQueue([job(42, 'filament_wait', 'Waiting for filament: no PETG loaded · priority in 30 h')]);
    render(<QueueNewPage />);

    await screen.findAllByText('bracket-42.3mf');
    expect(() => getByHint(HINT)).toThrow();
  });
});

describe('Settings – loaded filament first', () => {
  const mockSettings = {
    save_thumbnails: true,
    capture_finish_photo: true,
    default_filament_cost: 25.0,
    currency: 'USD',
    ams_humidity_good: 40,
    ams_humidity_fair: 60,
    ams_temp_good: 30,
    ams_temp_fair: 35,
    time_format: 'system',
    date_format: 'system',
    mqtt_enabled: false,
    spoolman_enabled: false,
    ha_enabled: false,
    check_updates: false,
    check_printer_firmware: false,
    bed_cooled_threshold: 35,
    queue_loaded_filament_first: false,
    queue_max_wait_hours: 48,
  };

  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/notifications/', () => HttpResponse.json([])),
      http.get('/api/v1/api-keys/', () => HttpResponse.json([])),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
    );
  });

  async function openPrintingTab(overrides: Record<string, unknown> = {}) {
    server.use(http.get('/api/v1/settings/', () => HttpResponse.json({ ...mockSettings, ...overrides })));
    const user = userEvent.setup();
    render(<SettingsPage />);
    await waitFor(() => expect(screen.getAllByText('Printing').length).toBeGreaterThan(0));
    await user.click(screen.getAllByText('Printing')[0]);
    const toggle = await screen.findByLabelText('Loaded filament first', {}, { timeout: 5000 });
    return { user, toggle, maxWait: screen.getByLabelText('Maximum wait (hours)') };
  }

  it('is off with its maximum wait locked until it is turned on', async () => {
    const { toggle, maxWait } = await openPrintingTab();
    expect(toggle).not.toBeChecked();
    expect(maxWait).toHaveValue(48);
    expect(maxWait).toBeDisabled();
    expect(screen.getByText(/Empty – no limit/)).toBeInTheDocument();
  }, 20000);

  it('saves the switch and an empty maximum wait as no limit', async () => {
    let saved: Record<string, unknown> | null = null;
    server.use(
      http.put('/api/v1/settings/', async ({ request }) => {
        saved = { ...(saved ?? {}), ...((await request.json()) as Record<string, unknown>) };
        return HttpResponse.json({ ...mockSettings, ...saved });
      }),
    );
    const { user, toggle, maxWait } = await openPrintingTab();
    // The page holds back auto-save briefly after the settings load.
    await new Promise((resolve) => setTimeout(resolve, 200));

    await user.click(toggle);
    await waitFor(() => expect(saved?.queue_loaded_filament_first).toBe(true), { timeout: 5000 });
    expect(maxWait).toBeEnabled();

    fireEvent.change(maxWait, { target: { value: '' } });
    fireEvent.blur(maxWait);
    await waitFor(() => expect(saved?.queue_max_wait_hours).toBeNull(), { timeout: 5000 });
  }, 20000);
});
