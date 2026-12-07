import { beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { QueueNewPage } from '../../pages/QueueNewPage';

const queue = (id: number, name: string) => ({
  id, printer_id: id, printer_name: name, printer_model: 'X1C', printer_tags: [], status: 'idle', is_paused: false,
  auto_distribute_eligible: true, last_activity_at: null, current_item_id: null, pending_count: 0, completed_count: 0,
  failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 0, created_at: '', updated_at: '',
});

const job = (id: number, queueId: number, position: number, name: string, batch: string | null = null) => ({
  id, queue_id: queueId, printer_id: queueId, archive_id: null, library_file_id: id, library_file_name: name, position,
  status: 'pending', print_time_seconds: 3600, filament_used_grams: 12, scheduled_time: null, manual_start: false,
  waiting_reason: null, batch_id: batch, origin: 'queue', created_at: '2026-12-06T00:00:00Z',
});

describe('QueueNewPage', () => {
  beforeEach(() => {
    // A view chosen in one test stays in the address (?view=) for the next one.
    window.history.replaceState(null, '', '/');
    // These read the real queues; the demo has its own test below.
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: false }));
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([queue(1, 'Alpha'), queue(2, 'Beta')])),
      http.get('/api/v1/queue/', () => HttpResponse.json([
        job(100, 1, 1, 'bracket.3mf', 'b1'),
        job(101, 1, 2, 'bracket.3mf', 'b1'),
        job(200, 2, 1, 'hook.3mf'),
        { ...job(300, 2, 0, 'running.3mf'), status: 'printing' },
      ])),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 3, groups: [] })),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([{
        id: 900, position: 1, status: 'pending', batch_id: null, waiting_reason: null, target_model: 'P1S',
        library_file_id: 9, library_file_name: 'clip.3mf', archive_id: null, been_jumped: false, created_at: '',
      }])),
    );
  });

  it('lists printer work, a batch as one group, and the AutoQueue', async () => {
    render(<QueueNewPage />);
    expect(await screen.findByText('hook.3mf')).toBeInTheDocument();
    expect(screen.getByText('bracket — copies: 2')).toBeInTheDocument();
    expect(screen.getByText('clip.3mf')).toBeInTheDocument();
  });

  describe('a printer’s failed jobs, read from the farm', () => {
    const failedJob = (extra: Record<string, unknown> = {}) => ({
      ...job(500, 2, 3, 'clamp.3mf'), status: 'failed', error_code: null, error_message: 'Nozzle clogged',
      completed_at: '2026-12-07T08:00:00Z', created_by_id: null, ...extra,
    });
    const serve = (failed: object[], asked: (string | null)[] = []) => server.use(
      http.get('/api/v1/queue/', ({ request }) => {
        const status = new URL(request.url).searchParams.get('status');
        asked.push(status);
        // The page reads what stands below the queues in one request: failed, skipped and cancelled.
        return HttpResponse.json(status?.split(',').includes('failed') ? failed : [job(200, 2, 1, 'hook.3mf')]);
      }),
    );

    it('stand below the queue with their reason, and Retry sends the retry', async () => {
      const user = userEvent.setup();
      const asked: (string | null)[] = [];
      let retried = 0;
      serve([failedJob()], asked);
      server.use(http.post('/api/v1/queue/500/retry', () => {
        retried += 1;
        return HttpResponse.json({});
      }));
      render(<QueueNewPage />);
      expect(await screen.findByText('clamp.3mf')).toBeInTheDocument();
      expect(screen.getByText('Nozzle clogged')).toBeInTheDocument();
      expect(asked).toContain('failed,skipped,cancelled');
      await user.click(screen.getByRole('button', { name: 'Retry' }));
      await vi.waitFor(() => expect(retried).toBe(1));
    });

    it('offer no Retry while the plate waits for its answer, as the old card did', async () => {
      serve([failedJob({ plate_answer_required: true })]);
      render(<QueueNewPage />);
      await screen.findByText('clamp.3mf');
      expect(screen.getByTitle(/waiting for a plate answer/i)).toBeDisabled();
    });
  });

  it('links a list row to its printer on the Printers page, as a printer card does', async () => {
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    const links = screen.getAllByTestId('queue-row-printer-link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual(expect.arrayContaining(['/#printer-1', '/#printer-2']));
    expect(links.find((link) => link.textContent === 'Beta')).toHaveAttribute('title', 'Open printer page');
  });

  it('puts running prints first, then the printer queues, then the AutoQueue', async () => {
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    const order = ['running.3mf', 'hook.3mf', 'clip.3mf'].map((name) => screen.getByText(name));
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('shows a section per printer, the AutoQueue last', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('Beta')).toBeInTheDocument();
    // The old cards' commands on every printer section, and the AutoQueue's own.
    expect(screen.getAllByTitle('Load from library').length).toBeGreaterThanOrEqual(3);
    expect(screen.getAllByTitle('Pause queue')).toHaveLength(2);
    const sections = [...document.querySelectorAll('section')];
    expect(sections.at(-1)?.id).toBe('auto-queue');
  });

  it('shows the slots of the staggered start, per group, while the stagger is on', async () => {
    server.use(http.get('/api/v1/queue/stagger-state', () => HttpResponse.json({
      enabled: true,
      groups: [
        { label: 'Phase A', tag_id: 1, location_id: null, color: '#ff0000', occupied: 1, cap: 2, next_free_in_seconds: 90, slots: [] },
        { label: 'Phase B', tag_id: 2, location_id: null, color: null, occupied: 0, cap: 2, next_free_in_seconds: null, slots: [] },
      ],
    })));
    render(<QueueNewPage />);
    expect(await screen.findByText(/Phase A: 1\/2 · Phase B: 0\/2/)).toBeInTheDocument();
    expect(screen.getByText(/next free in 1m 30s/)).toBeInTheDocument();
    // The stats tiles sit closer to the strip below them.
    expect(screen.getByText('Awaiting routing').closest('.grid')).toHaveClass('mb-2');
  });

  it('opens the status monitor on its queue view, as the old page did', async () => {
    const user = userEvent.setup();
    const opened: string[] = [];
    const open = vi.spyOn(window, 'open').mockImplementation((url) => {
      opened.push(String(url));
      return null;
    });
    render(<QueueNewPage />);
    await user.click(await screen.findByRole('button', { name: 'Open monitor' }));
    expect(opened).toHaveLength(1);
    expect(opened[0]).toContain('queues');
    open.mockRestore();
  });

  it('switches shortest job first on the farm, the full name on hover', async () => {
    const user = userEvent.setup();
    const sent: unknown[] = [];
    server.use(http.put('/api/v1/settings/', async ({ request }) => {
      sent.push(await request.json());
      return HttpResponse.json({});
    }));
    render(<QueueNewPage />);
    const sjf = await screen.findByTestId('queue-sjf');
    expect(sjf).toHaveTextContent('SJF');
    expect(sjf).toHaveAttribute('title', expect.stringContaining('Shortest job first'));
    expect(sjf).toHaveAttribute('aria-pressed', 'false');
    await user.click(sjf);
    await vi.waitFor(() => expect(sent).toEqual([{ queue_shortest_first: true }]));
  });

  it('in the demo, flips shortest job first without writing to the farm', async () => {
    const user = userEvent.setup();
    let written = 0;
    server.use(http.put('/api/v1/settings/', () => {
      written += 1;
      return HttpResponse.json({});
    }));
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    render(<QueueNewPage />);
    const sjf = await screen.findByTestId('queue-sjf');
    await user.click(sjf);
    expect(sjf).toHaveAttribute('aria-pressed', 'true');
    expect(written).toBe(0);
  });

  it('searches the printers in the list and by printer, the AutoQueue always kept', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.type(screen.getByRole('textbox', { name: 'Search queues…' }), 'beta');
    await vi.waitFor(() => expect(screen.queryByText('bracket — copies: 2')).not.toBeInTheDocument());
    expect(screen.getByText('hook.3mf')).toBeInTheDocument();
    expect(screen.getByText('clip.3mf')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    expect(screen.queryByText('Alpha')).not.toBeInTheDocument();
    expect(screen.getByText('Beta')).toBeInTheDocument();
    expect([...document.querySelectorAll('section')].at(-1)?.id).toBe('auto-queue');
  });

  it('searches the jobs by name when switched to them, the AutoQueue among them, and moves nothing meanwhile', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    expect(screen.queryAllByTitle('Drag to reorder').length).toBeGreaterThan(0);
    await user.click(screen.getByTestId('queue-search-mode-jobs'));
    await user.type(screen.getByRole('textbox', { name: 'Search jobs…' }), 'brack');
    await vi.waitFor(() => expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument());
    expect(screen.getByText('bracket — copies: 2')).toBeInTheDocument();
    expect(screen.queryByText('clip.3mf')).not.toBeInTheDocument();
    // While rows are hidden a drop could land anywhere: nothing is dragged.
    expect(screen.queryAllByTitle('Drag to reorder')).toHaveLength(0);
    // By printer: only the card with a match, and the AutoQueue's, last.
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.queryByText('Beta')).not.toBeInTheDocument();
    expect([...document.querySelectorAll('section')].at(-1)?.id).toBe('auto-queue');
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!)).toMatchObject({ searchMode: 'jobs', search: 'brack' });
  });

  it('says so when no job matches', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByTestId('queue-search-mode-jobs'));
    await user.type(screen.getByRole('textbox', { name: 'Search jobs…' }), 'nothing like it');
    expect(await screen.findByTestId('queue-no-jobs-match')).toBeInTheDocument();
  });

  it('says so when no printer matches, and still shows the AutoQueue', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.type(screen.getByRole('textbox', { name: 'Search queues…' }), 'nothing like it');
    expect(await screen.findByTestId('queue-no-printers-match')).toBeInTheDocument();
    expect(screen.getByText('clip.3mf')).toBeInTheDocument();
  });

  it('orders the printers by the chosen sort, the AutoQueue still last', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const names = () => [...document.querySelectorAll('section')].map((section) => section.id || section.textContent?.match(/Alpha|Beta/)?.[0]);
    expect(names()).toEqual(['Alpha', 'Beta', 'auto-queue']);
    await user.click(screen.getByTitle('Sort descending'));
    expect(names()).toEqual(['Beta', 'Alpha', 'auto-queue']);
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!).printerSortAsc).toBe(false);
  });

  it('offers the list its own order, by expected start, and every printer order', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    expect(screen.getByRole('option', { name: 'Expected start', hidden: true })).toBeInTheDocument();
    // Printer by printer, by name from Z: Beta's job before Alpha's batch, though the batch starts first.
    await user.selectOptions(screen.getByDisplayValue('Expected start'), 'name');
    await user.click(screen.getByTitle('Sort descending'));
    const [hook, batch, clip] = ['hook.3mf', 'bracket — copies: 2', 'clip.3mf'].map((name) => screen.getByText(name));
    expect(hook.compareDocumentPosition(batch) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(batch.compareDocumentPosition(clip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    expect(screen.queryByRole('option', { name: 'Expected start', hidden: true })).not.toBeInTheDocument();
  });

  it('comes back with the search, the filters and the order of each view as this viewer left them', async () => {
    const user = userEvent.setup();
    const first = render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.type(screen.getByRole('textbox', { name: 'Search queues…' }), 'beta');
    await user.selectOptions(screen.getByDisplayValue('Expected start'), 'model');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    await user.click(screen.getByTitle('Sort descending'));
    first.unmount();
    window.history.replaceState(null, '', '/?view=list');
    render(<QueueNewPage />);
    expect(await screen.findByRole('textbox', { name: 'Search queues…' })).toHaveValue('beta');
    expect(screen.getByDisplayValue('Model')).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!)).toMatchObject({
      search: 'beta', listSort: 'model', listSortAsc: true, printerSort: 'name', printerSortAsc: false,
    });
  });

  it('shows the farm at a glance above the queue, its time left from the server', async () => {
    server.use(http.get('/api/v1/queue/forecast', () => HttpResponse.json({
      free_at: null, free_seconds: 5400, unknown_prints: 0, printers: [],
    })));
    render(<QueueNewPage />);
    expect(await screen.findByText('Awaiting routing')).toBeInTheDocument();
    expect(await screen.findByText('1h 30m')).toBeInTheDocument();
    // No stagger strip: the page's own spacing.
    expect(screen.getByText('Awaiting routing').closest('.grid')).not.toHaveClass('mb-2');
  });

  it('in the demo, works out the time left itself', async () => {
    let asked = 0;
    server.use(http.get('/api/v1/queue/forecast', () => {
      asked += 1;
      return HttpResponse.json({ free_at: null, free_seconds: 0, unknown_prints: 0, printers: [] });
    }));
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    render(<QueueNewPage />);
    expect(await screen.findByText('Awaiting routing')).toBeInTheDocument();
    expect(asked).toBe(0);
  });

  it('draws a made-up stagger strip in the demo, without asking the farm', async () => {
    let asked = 0;
    server.use(http.get('/api/v1/queue/stagger-state', () => {
      asked += 1;
      return HttpResponse.json({ enabled: false, groups: [] });
    }));
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    render(<QueueNewPage />);
    expect(await screen.findByText(/Phase 1: \d\/2 · Phase 2: \d\/2 · Phase 3: \d\/2/)).toBeInTheDocument();
    expect(asked).toBe(0);
  });

  it('opens in the view this viewer last chose, keeping the other preferences', async () => {
    const user = userEvent.setup();
    const first = render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    first.unmount();
    // Back to the page without ?view= (the sidebar's link).
    window.history.replaceState(null, '', '/');
    render(<QueueNewPage />);
    expect(await screen.findByRole('button', { name: /by printer/i })).toHaveAttribute('aria-pressed', 'true');
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!)).toEqual({
      demo: false, view: 'printer', collapsed: [], timelineAuto: true,
      search: '', searchMode: 'printers', statusFilter: 'all', locationFilter: 'all', hideOffline: false,
      listSort: 'start', listSortAsc: true, printerSort: 'name', printerSortAsc: true,
    });
  });

  it('folds a section to its header and keeps it folded on the next visit', async () => {
    const user = userEvent.setup();
    const first = render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const beta = screen.getByText('Beta').closest('section')!;
    await user.click(within(beta).getByRole('button', { name: 'Collapse' }));
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    // The other printer's work is still there.
    expect(screen.getByText('bracket — copies: 2')).toBeInTheDocument();
    first.unmount();
    render(<QueueNewPage />);
    const again = (await screen.findByText('Beta')).closest('section')!;
    expect(within(again).getByRole('button', { name: 'Expand' })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    await user.click(within(again).getByRole('button', { name: 'Expand' }));
    expect(await screen.findByText('hook.3mf')).toBeInTheDocument();
  });

  it('expands a group into its copies, each tagged with the group', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await user.click(await screen.findByText('bracket — copies: 2'));
    // The group's title, then the same tag on each of its two copies.
    expect(screen.getAllByText('bracket — copies: 2')).toHaveLength(3);
  });

  it('demo: jobs come from the archive and their commands stay on the page', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    const sent: string[] = [];
    server.use(
      http.get('/api/v1/archives/', () => HttpResponse.json({
        data: [
          { id: 7, print_name: 'Gear 32T', filename: 'gear.3mf', thumbnail_path: null, print_time_seconds: 5400, filament_used_grams: 30, filament_type: 'PLA', filament_color: '#ffffff', sliced_for_model: 'X1C', bed_type: 'Textured PEI Plate', plate_index: 1 },
          { id: 8, print_name: 'Bracket M6', filename: 'bracket.3mf', thumbnail_path: null, print_time_seconds: 2400, filament_used_grams: 14, filament_type: 'PETG', filament_color: '#000000', sliced_for_model: 'X1C', bed_type: 'Cool Plate', plate_index: 1 },
        ],
        meta: { page: 1, per_page: 80, total: 2, pages: 1 },
      })),
      http.post('/api/v1/queue/:id/cancel', ({ params }) => {
        sent.push(String(params.id));
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    expect(await screen.findByText('Demo data')).toBeInTheDocument();
    // The real rows are not read; the made-up ones carry the archive's names.
    expect(await screen.findAllByText(/Gear 32T|Bracket M6/)).not.toHaveLength(0);
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    // A running print carries the printer card's filament line, made up like the print.
    expect(screen.getAllByTestId('usage-projection').length).toBeGreaterThan(0);
    const before = screen.getAllByTitle('Cancel item').length;
    await user.click(screen.getAllByTitle('Cancel item')[0]);
    expect(screen.getAllByTitle('Cancel item')).toHaveLength(before - 1);
    expect(sent).toEqual([]);
  });

  it('demo: a finished printer asks for its plate in the list, and the answer stays on the page', async () => {
    const gear = { id: 7, print_name: 'Gear 32T', filename: 'gear.3mf', thumbnail_path: null, print_time_seconds: 5400, filament_used_grams: 30, filament_type: 'PLA', filament_color: '#ffffff', sliced_for_model: 'X1C', bed_type: 'Textured PEI Plate', plate_index: 1, extra_data: null };
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true, view: 'list' }));
    const sent: string[] = [];
    server.use(
      // The demo's third printer is the one that finished.
      http.get('/api/v1/queues/', () => HttpResponse.json([queue(1, 'Alpha'), queue(2, 'Beta'), queue(3, 'Gamma')])),
      // One archive, so the finished print borrows it — its facts and every mark the demo puts on it.
      http.get('/api/v1/archives/', () => HttpResponse.json({ data: [gear], meta: { page: 1, per_page: 80, total: 1, pages: 1 } })),
      http.get('/api/v1/archives/7', () => HttpResponse.json(gear)),
      http.get('/api/v1/printers/:id/waiting-print', () => {
        sent.push('waiting-print');
        return HttpResponse.json({});
      }),
      http.post('/api/v1/printers/:id/clear-plate', () => {
        sent.push('clear-plate');
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    // The made-up plate holds parts to grade; the row carries the archive's marks.
    await user.click(await screen.findByTestId('plate-defects-toggle'));
    expect(screen.getByTestId('plate-defects-fields')).toBeInTheDocument();
    expect(await screen.findByTestId('archive-outcome-unchecked')).toBeInTheDocument();
    expect(screen.getAllByText('SWAP').length).toBeGreaterThan(0);
    // The result is recorded on the page; the plate still asks for its answer.
    await user.click(screen.getByTestId('plate-defects-confirm'));
    expect(screen.getByTestId('plate-defects-confirmed')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Clear plate/ }));
    expect(screen.getByText('Plate cleared - ready for next print')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Repeat print/ })).not.toBeInTheDocument();
    expect(sent).toEqual([]);
  });

  it('demo: a printer halted by its failed print and one paused by its operator, counted above and resumed on the page', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true, view: 'printer' }));
    const sent: string[] = [];
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json(['A', 'B', 'C', 'D', 'E', 'F', 'G'].map((name, index) => queue(index + 1, name)))),
      http.get('/api/v1/archives/', () => HttpResponse.json({ data: [], meta: { page: 1, per_page: 80, total: 0, pages: 1 } })),
      http.patch('/api/v1/queues/:id', ({ params }) => {
        sent.push(`queue ${params.id}`);
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    const tile = (label: string) => screen.getByText(label).parentElement!;
    // The fifth printer (its last print failed) is halted by the error; the seventh (offline) paused by its operator.
    await vi.waitFor(() => expect(tile('Stopped')).toHaveTextContent('error 1 · paused 1'));
    expect(tile('Stopped')).toHaveTextContent('2');
    // Below the queues: six failures on three printers plus the AutoQueue's failed job; a skipped job and a batch of
    // two, a cancelled job and a batch of two.
    expect(tile('Need attention')).toHaveTextContent('13');
    expect(tile('Need attention')).toHaveTextContent('failed 7 · cancelled 3 · skipped 3');
    const resumes = screen.getAllByTitle('Resume queue');
    expect(resumes).toHaveLength(2);
    await user.click(resumes[0]);
    await vi.waitFor(() => expect(tile('Stopped')).toHaveTextContent('paused 1'));
    expect(tile('Stopped')).not.toHaveTextContent('error');
    expect(screen.getAllByTitle('Resume queue')).toHaveLength(1);
    expect(sent).toEqual([]);
  });

  it('demo: skipped, cancelled and failed jobs stand below the queue in that order, and their commands stay on the page', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    const sent: string[] = [];
    server.use(
      http.get('/api/v1/archives/', () => HttpResponse.json({ data: [], meta: { page: 1, per_page: 80, total: 0, pages: 1 } })),
      http.post('/api/v1/queue/:id/retry', ({ params }) => {
        sent.push(`retry ${params.id}`);
        return HttpResponse.json({});
      }),
      http.delete('/api/v1/queue/:id', ({ params }) => {
        sent.push(`delete ${params.id}`);
        return HttpResponse.json({});
      }),
      http.post('/api/v1/queue/:id/unskip', ({ params }) => {
        sent.push(`unskip ${params.id}`);
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    // Two printers: the first has one failure, the second two different ones.
    expect(await screen.findByText(/^Adhesion failure: /)).toBeInTheDocument();
    expect(screen.getByText(/^Clogged nozzle: /)).toBeInTheDocument();
    expect(screen.getByText(/^Dispatch: upload failed: /)).toBeInTheDocument();
    // «Remove from queue» belongs to a printer job below its queue only (the AutoQueue's failed job has its own retry):
    // the first printer's skipped job, the second's cancelled one, and the three failures.
    const removes = () => screen.getAllByTitle('Remove from queue');
    expect(removes()).toHaveLength(5);
    // In the list they sit below every printer's queued work and above the AutoQueue: skipped, cancelled, failed.
    const follows = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(follows(screen.getAllByTitle('Cancel item').at(-1)!, removes()[0])).toBe(true);
    expect(follows(removes().at(-1)!, screen.getAllByTitle('Assign now')[0])).toBe(true);
    const rowOf = (button: Element) => button.parentElement!.parentElement!;
    expect(removes().map((button) => within(rowOf(button)).getByText(/^(Skipped|Cancelled|Failed)$/).textContent))
      .toEqual(['Skipped', 'Cancelled', 'Failed', 'Failed', 'Failed']);
    // A skipped job goes back to its queue; a cancelled one runs again; a failed one is removed.
    await user.click(within(rowOf(removes()[0])).getByTitle('Return to queue'));
    expect(removes()).toHaveLength(4);
    await user.click(within(rowOf(removes()[0])).getByTitle('Retry'));
    expect(removes()).toHaveLength(3);
    await user.click(removes()[0]);
    expect(removes()).toHaveLength(2);
    expect(sent).toEqual([]);
  });
});
