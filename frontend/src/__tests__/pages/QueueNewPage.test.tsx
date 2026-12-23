import { beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, getAllByHint, getByHint, queryAllByHint } from '../utils';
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
    localStorage.removeItem('queueNewPrefs');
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
        id: 900, position: 1, status: 'pending', batch_id: null, waiting_reason: null, target_model: 'P1S', project_line_id: 47,
        library_file_id: 9, library_file_name: 'clip.3mf', archive_id: null, been_jumped: false, created_at: '',
      }])),
    );
  });

  it('lists printer work, a batch as one group, and the AutoQueue', async () => {
    render(<QueueNewPage />);
    expect(await screen.findByText('hook.3mf')).toBeInTheDocument();
    expect(screen.getByText('bracket – copies: 2')).toBeInTheDocument();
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
      expect(getByHint(/waiting for a plate answer/i)).toBeDisabled();
    });
  });

  it('links a list row to its printer on the Printers page, as a printer card does', async () => {
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    const links = screen.getAllByTestId('queue-row-printer-link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual(expect.arrayContaining(['/#printer-1', '/#printer-2']));
    expect(links.find((link) => link.textContent === 'Beta')).toHaveAttribute('data-hint', 'Open printer page');
  });

  it('puts running prints first, then the printer queues, then the AutoQueue', async () => {
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    const order = ['running.3mf', 'hook.3mf', 'clip.3mf'].map((name) => screen.getByText(name));
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('matches the farm clock by printer id and omits uncertain forecasts in Conveyor', async () => {
    const free = new Date(Date.now() + 5 * 3600_000).toISOString();
    server.use(
      http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ queue_printer_view: 'conveyor' })),
      http.get('/api/v1/queue/forecast', () => HttpResponse.json({ printers: [
        { printer_id: 2, free_at: free, free_seconds: 18_000, unknown_prints: 1 },
        { printer_id: 1, free_at: free, free_seconds: 18_000, unknown_prints: 0 },
      ] })),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const lanes = await screen.findByTestId('queue-conveyor');
    const clock = await within(lanes).findByRole('time');
    expect(clock).toHaveAttribute('datetime', free);
    expect(clock.closest('[data-testid="conveyor-summary"]')).toHaveTextContent('bracket.3mf');
  });

  it('keeps a wait, mapped tray warnings and a runout on their own folded printers', async () => {
    const tray = { label: 'A2', type: 'PLA', mismatch: true, wanted: 'PETG', empty: false };
    server.use(
      http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ queue_printer_view: 'conveyor' })),
      http.get('/api/v1/queue/', () => HttpResponse.json([
        { ...job(101, 1, 1, 'part.3mf'), waiting_reason: 'Load PETG', filaments: [
          { type: 'PETG', tray }, { type: 'PETG', tray: { ...tray, label: 'A3', empty: true, mismatch: false, backups: ['B1'] } },
        ] },
      ])),
      http.get('/api/v1/queue/todo', () => HttpResponse.json({ count: 1, groups: [
        { printer_id: 2, entries: [{ kind: 'filament_runout', jobs: [], detail: 'AMS B Slot 3',
          filaments: [{ type: 'PLA', color_name: 'Red' }] }] },
      ] })),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('part.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const lanes = await screen.findByTestId('queue-conveyor');
    const held = within(lanes).getByText('part.3mf', { selector: 'span' }).closest('[data-testid="conveyor-summary"]');
    expect(held).toHaveTextContent('Load PETG');
    expect(held).toHaveTextContent('A2');
    expect(held).toHaveTextContent('A3');
    expect(held).not.toHaveTextContent('AMS B Slot 3');
    const paused = (await within(lanes).findByText(/AMS B Slot 3/)).closest('[data-testid="conveyor-summary"]');
    expect(paused).toHaveTextContent('PLA Red');
    expect(within(lanes).queryByRole('time')).toBeNull();
  });

  it('leaves no empty column before the jobs of a printer with nothing to say about now in Conveyor', async () => {
    server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ queue_printer_view: 'conveyor' })));
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const lanes = await screen.findByTestId('queue-conveyor');
    const summary = (name: string) => within(lanes).getAllByText(name)[0].closest<HTMLElement>('[data-testid="conveyor-summary"]')!;
    expect(within(summary('running.3mf')).getByTestId('conveyor-now')).toHaveTextContent('running.3mf');
    expect(summary('bracket.3mf').firstElementChild).toHaveTextContent('bracket.3mf');
  });

  it('keeps quick controls, vertical job details and AutoQueue in Conveyor without changing Classic folds', async () => {
    server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ queue_printer_view: 'conveyor' })));
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    expect(screen.queryByTestId('queue-conveyor')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const lanes = await screen.findByTestId('queue-conveyor');
    expect(within(lanes).getAllByTestId('conveyor-summary')).toHaveLength(2);
    expect(within(lanes).getByText('clip.3mf')).toBeInTheDocument();
    expect(within(lanes).getByText('running.3mf')).toBeInTheDocument();
    expect(within(lanes).getByRole('button', { name: 'Rebalance' })).toBeInTheDocument();
    await user.click(within(lanes).getByRole('button', { name: /Selected jobs will be cancelled: 2/ }));
    expect(await screen.findByText(/Alpha.*Selected jobs will be cancelled: 2/)).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(getAllByHint('Pause queue')).toHaveLength(2);
    expect(getAllByHint('Load from library')).toHaveLength(3);
    await user.click(within(lanes).getByRole('button', { name: /Cancel item.*hook/ }));
    expect(await screen.findByText(/Beta.*hook/)).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(within(lanes).getAllByText('bracket.3mf')[0]);
    expect(await screen.findByText('bracket – copies: 2')).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!).collapsed).toEqual([]);
    await user.click(screen.getByRole('button', { name: /^list$/i }));
    expect(screen.queryByTestId('queue-conveyor')).not.toBeInTheDocument();
  });

  it('shows a section per printer, the AutoQueue last', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('Beta')).toBeInTheDocument();
    // The old cards' commands on every printer section, and the AutoQueue's own.
    expect(getAllByHint('Load from library').length).toBeGreaterThanOrEqual(3);
    expect(getAllByHint('Pause queue')).toHaveLength(2);
    const sections = [...document.querySelectorAll('section')];
    expect(sections.at(-1)?.id).toBe('auto-queue');
  });

  it('says why a printer whose plate changer is empty gets nothing, by printer and in the list (upstream #3575)', async () => {
    const user = userEvent.setup();
    // Gamma has nothing queued: without the mark it would read as an idle printer with an empty queue.
    server.use(http.get('/api/v1/queues/', () => HttpResponse.json([
      queue(1, 'Alpha'), queue(2, 'Beta'), { ...queue(3, 'Gamma'), plate_changer_empty: true, plate_capacity: 8 },
    ])));
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    // The list names it above the rows: it has none of its own.
    expect(screen.getByTestId('queue-plate-changer-holds')).toHaveTextContent('Gamma');
    expect(screen.getByText('Stopped').parentElement).toHaveTextContent('no plates 1');
    await user.click(screen.getByRole('button', { name: /by printer/i }));
    const gamma = screen.getByText('Gamma').closest('section')!;
    expect(within(gamma).getByTestId('queue-plate-changer-pill')).toBeInTheDocument();
    expect(within(gamma).getByTestId('queue-plate-changer-hold')).toBeInTheDocument();
    expect(screen.queryByTestId('queue-plate-changer-holds')).not.toBeInTheDocument();
    const alpha = screen.getByText('Alpha').closest('section')!;
    expect(within(alpha).queryByTestId('queue-plate-changer-pill')).not.toBeInTheDocument();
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
    await user.click(await screen.findByRole('button', { name: 'Monitor' }));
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
    expect(sjf).toHaveAttribute('data-hint', expect.stringContaining('Shortest job first'));
    expect(sjf).toHaveAttribute('aria-pressed', 'false');
    await user.click(sjf);
    await vi.waitFor(() => expect(sent).toEqual([{ queue_shortest_first: true }]));
  });

  it('searches the printers in the list and by printer, the AutoQueue always kept', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.type(screen.getByRole('textbox', { name: 'Search queues…' }), 'beta');
    await vi.waitFor(() => expect(screen.queryByText('bracket – copies: 2')).not.toBeInTheDocument());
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
    expect(queryAllByHint('Drag to reorder').length).toBeGreaterThan(0);
    await user.click(screen.getByTestId('queue-search-mode-jobs'));
    await user.type(screen.getByRole('textbox', { name: 'Search jobs by name or label…' }), 'brack');
    await vi.waitFor(() => expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument());
    expect(screen.getByText('bracket – copies: 2')).toBeInTheDocument();
    expect(screen.queryByText('clip.3mf')).not.toBeInTheDocument();
    // While rows are hidden a drop could land anywhere: nothing is dragged.
    expect(queryAllByHint('Drag to reorder')).toHaveLength(0);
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
    await user.type(screen.getByRole('textbox', { name: 'Search jobs by name or label…' }), 'nothing like it');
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
    await user.click(getByHint('Sort descending'));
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
    await user.click(getByHint('Sort descending'));
    const [hook, batch, clip] = ['hook.3mf', 'bracket – copies: 2', 'clip.3mf'].map((name) => screen.getByText(name));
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
    await user.click(getByHint('Sort descending'));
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
      view: 'printer', collapsed: [], conveyorOpen: [], timelineAuto: true,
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
    expect(screen.getByText('bracket – copies: 2')).toBeInTheDocument();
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
    await user.click(await screen.findByText('bracket – copies: 2'));
    // The group's title, then the same tag on each of its two copies.
    expect(screen.getAllByText('bracket – copies: 2')).toHaveLength(3);
  });

  it('counts the jobs standing below the queues as needing attention, never the queue’s print history', async () => {
    server.use(
      // The queue's failed and cancelled counters are its archives: 49 failed prints in its history.
      http.get('/api/v1/queues/', () => HttpResponse.json([{ ...queue(1, 'Alpha'), failed_count: 49, cancelled_count: 33 }])),
      http.get('/api/v1/queue/', ({ request }) => {
        const status = new URL(request.url).searchParams.get('status');
        return HttpResponse.json(status?.split(',').includes('failed')
          ? [{ ...job(500, 1, 3, 'clamp.3mf'), status: 'failed', error_message: 'Nozzle clogged' }]
          : []);
      }),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
    );
    render(<QueueNewPage />);
    const tile = () => screen.getByText('Need attention').parentElement!;
    await vi.waitFor(() => expect(tile()).toHaveTextContent('failed 1'));
    expect(tile().textContent).toBe('Need attention1failed 1');
  });

  it('counts a halted queue and a paused one above, and Resume releases the halted one on the farm', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ view: 'printer' }));
    const sent: unknown[] = [];
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([
        { ...queue(1, 'Alpha'), status: 'error' },
        { ...queue(2, 'Beta'), is_paused: true },
      ])),
      http.patch('/api/v1/queues/:id', async ({ params, request }) => {
        sent.push([Number(params.id), await request.json()]);
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    const tile = (label: string) => screen.getByText(label).parentElement!;
    await vi.waitFor(() => expect(tile('Stopped')).toHaveTextContent('error 1 · paused 1'));
    expect(tile('Stopped')).toHaveTextContent('2');
    const resumes = getAllByHint('Resume queue');
    expect(resumes).toHaveLength(2);
    await user.click(resumes[0]);
    // A queue halted by an error is released to idle, not only unpaused.
    await vi.waitFor(() => expect(sent).toEqual([[1, { is_paused: false, status: 'idle' }]]));
  });

});
