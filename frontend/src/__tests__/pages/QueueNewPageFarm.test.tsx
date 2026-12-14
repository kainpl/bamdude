/**
 * The Queue page against the farm: the rules the old page, its cards and its AutoQueue panel
 * kept, asked of the page that replaced them.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, findAllByHint, findByHint, getByHint, queryByHint } from '../utils';
import { server } from '../mocks/server';
import { QueueNewPage } from '../../pages/QueueNewPage';
import { ApiError, api } from '../../api/client';
import { getColorName } from '../../utils/colors';
import type { AutoQueueItem, LibraryFileListItem, LibraryGroupingMetadata, OrderCandidate } from '../../api/client';

const queue = (id: number, name: string) => ({
  id, printer_id: id, printer_name: name, printer_model: 'P1S', printer_tags: [], status: 'idle', is_paused: false,
  auto_distribute_eligible: true, last_activity_at: null, current_item_id: null, pending_count: 0, completed_count: 0,
  failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 0, created_at: '', updated_at: '',
});

const job = (id: number, queueId: number, name: string, extra: Record<string, unknown> = {}) => ({
  id, queue_id: queueId, printer_id: queueId, archive_id: null, library_file_id: id, library_file_name: name, position: id,
  status: 'pending', print_time_seconds: 3600, scheduled_time: null, manual_start: false, waiting_reason: null,
  batch_id: null, origin: 'queue', created_at: '2026-12-06T00:00:00Z', created_by_id: null, ...extra,
});

function routerRow(overrides: Partial<AutoQueueItem>): AutoQueueItem {
  return {
    id: 1, archive_id: null, library_file_id: 5, project_id: 4, project_line_id: 9, target_model: 'P1S',
    target_location: null, target_location_id: null, required_filament_types: ['PLA'], filament_overrides: null,
    force_color_match: false, plate_id: 1, position: 1, scheduled_time: null, manual_start: false, auto_off_after: false,
    require_previous_success: false, bed_levelling: 'on', flow_cali: 'on', layer_inspect: false, timelapse: false,
    use_ams: true, mesh_mode_fast_check: true, execute_swap_macros: true, swap_macro_events: null, selected_macro_ids: null,
    status: 'pending', waiting_reason: null, assigned_to_item_id: null, assigned_at: null, cancelled_at: null,
    print_time_seconds: 3600, been_jumped: false, batch_id: null, created_at: '2026-09-10T10:00:00Z', created_by_id: null,
    library_file_name: 'lamp.gcode.3mf',
    ...overrides,
  };
}

/** The farm's rows, by status: one request may ask several (`pending,printing`). */
function serve({ queues = [queue(1, 'Alpha')], rows = {}, auto = [] }: {
  queues?: ReturnType<typeof queue>[];
  rows?: Record<string, unknown[]>;
  auto?: AutoQueueItem[];
} = {}) {
  server.use(
    http.get('/api/v1/queues/', () => HttpResponse.json(queues)),
    http.get('/api/v1/queue/', ({ request }) => {
      const statuses = (new URL(request.url).searchParams.get('status') ?? 'pending').split(',');
      return HttpResponse.json(statuses.flatMap((status) => rows[status] ?? []));
    }),
    http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
    http.get('/api/v1/auto-queue/', () => HttpResponse.json(auto)),
  );
}

/** The page as a viewer left it: in the given view. */
function openAt(url: string) {
  window.history.replaceState(null, '', url);
}

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.setItem('queueNewPrefs', JSON.stringify({}));
  openAt('/queue');
});

describe('a link into the AutoQueue (a returned job’s «see it in the AutoQueue»)', () => {
  // The link is `/queue#auto-job-N`: the view is the viewer's own — the list, «By printer», or the timeline,
  // which has no rows to land on and gives way to «By printer».
  it.each([['/queue#auto-job-27', 'list'], ['/queue?view=printer#auto-job-27', 'list'], ['/queue#auto-job-27', 'timeline']])(
    'is followed once the AutoQueue’s rows arrive, at %s (left in %s)', async (url, left) => {
      localStorage.setItem('queueNewPrefs', JSON.stringify({ view: left }));
      serve();
      openAt(url);
      const scrolledTo: string[] = [];
      const original = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');
      Object.defineProperty(Element.prototype, 'scrollIntoView', {
        configurable: true,
        value(this: Element) { scrolledTo.push(this.id); },
      });
      let deliver!: (items: AutoQueueItem[]) => void;
      vi.spyOn(api, 'getAutoQueue').mockImplementation(() => new Promise((resolve) => { deliver = resolve; }));
      try {
        render(<QueueNewPage />);
        await waitFor(() => expect(deliver).toBeTypeOf('function'));
        // The timeline has no rows to land on: the link opens «By printer».
        if (left === 'timeline') expect(new URLSearchParams(window.location.search).get('view')).toBe('printer');
        deliver([routerRow({ id: 27, unsent_return_count: 1, unsent_return_printer: 'P1S Workshop' })]);
        await screen.findByText(/Returned after a refused upload/);
        await waitFor(() => expect(scrolledTo).toEqual(['auto-job-27']));
        expect(window.location.hash).toBe('#auto-job-27');
      } finally {
        if (original) Object.defineProperty(Element.prototype, 'scrollIntoView', original);
        else Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
      }
    },
  );

  it('unfolds a folded AutoQueue to show the job', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ collapsed: ['auto'] }));
    serve({ auto: [routerRow({ id: 27, library_file_name: 'part.3mf' })] });
    openAt('/queue?view=printer#auto-job-27');
    render(<QueueNewPage />);
    expect(await screen.findByText('part.3mf')).toBeInTheDocument();
  });
});

it('shows only the printer the monitor named, until «Show all»', async () => {
  serve({
    queues: [queue(1, 'Alpha'), queue(2, 'Beta')],
    rows: { pending: [job(10, 1, 'alpha-job.3mf'), job(20, 2, 'beta-job.3mf')] },
  });
  openAt('/queue?monitorPrinter=2');
  const user = userEvent.setup();
  render(<QueueNewPage />);
  expect(await screen.findByText('beta-job.3mf')).toBeInTheDocument();
  expect(screen.queryByText('alpha-job.3mf')).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Printer #2 from monitor · Show all' }));
  expect(await screen.findByText('alpha-job.3mf')).toBeInTheDocument();
});

describe('the AutoQueue: a list the page does not have is not an empty queue', () => {
  beforeEach(() => openAt('/queue?view=printer'));

  it('says it is loading until the list arrives', async () => {
    serve();
    vi.spyOn(api, 'getAutoQueue').mockReturnValue(new Promise(() => {}));
    render(<QueueNewPage />);
    expect(await screen.findByText('Loading the auto-queue…')).toBeInTheDocument();
    expect(screen.queryByText('Drop a sliced file here to route it via auto-queue.')).toBeNull();
  });

  it('says the list could not be loaded instead of showing an empty queue', async () => {
    serve();
    vi.spyOn(api, 'getAutoQueue').mockRejectedValue(new ApiError('Forbidden', 403));
    render(<QueueNewPage />);
    await waitFor(() => expect(document.getElementById('auto-queue')).not.toBeNull());
    expect(await within(document.getElementById('auto-queue')!).findByRole('alert', {}, { timeout: 8000 }))
      .toHaveTextContent('This is not an empty queue.');
    expect(screen.queryByText('Drop a sliced file here to route it via auto-queue.')).toBeNull();
  }, 15_000);

  it('shows the empty hint only for a list that arrived empty', async () => {
    serve();
    render(<QueueNewPage />);
    expect(await screen.findByText('Drop a sliced file here to route it via auto-queue.')).toBeInTheDocument();
  });
});

describe('the AutoQueue’s rows', () => {
  beforeEach(() => openAt('/queue?view=printer'));

  it('show the material types and the exact colours by filament', async () => {
    serve({ auto: [routerRow({ required_filament_types: ['PLA', 'PETG'], force_color_match: true, forced_filament_colors: { 3: '#FF0000', 5: '00FF00FF' } })] });
    render(<QueueNewPage />);
    expect(await screen.findByText('PLA, PETG')).toBeInTheDocument();
    expect(screen.getByText('Filament 3: #FF0000 (exact)')).toBeInTheDocument();
    expect(screen.getByText('Filament 5: #00FF00 (exact)')).toBeInTheDocument();
  });

  it('offer Rebalance on a filed batch, sending every copy of it, and none on an unfiled row', async () => {
    serve({ auto: [
      routerRow({ id: 1, batch_id: 'b1', position: 1 }),
      routerRow({ id: 2, batch_id: 'b1', position: 2 }),
      routerRow({ id: 3, project_id: null, project_line_id: null, position: 3, library_file_name: 'loose.3mf' }),
    ] });
    const rebalance = vi.spyOn(api, 'rebalanceAutoQueueItems')
      .mockResolvedValue({ converted: 2, created: 4, cancelled: 0, moved_parts: 12, skipped: [] });
    const user = userEvent.setup();
    render(<QueueNewPage />);
    const buttons = await findAllByHint('Rebalance');
    expect(buttons).toHaveLength(1);
    await user.click(buttons[0]);
    await waitFor(() => expect(rebalance).toHaveBeenCalledWith([1, 2]));
    expect(await screen.findByText('Moved 12 parts: 2 prints re-targeted, 4 added')).toBeInTheDocument();
  });

  it('say why a row stayed, and where a moved row came from', async () => {
    serve({ auto: [routerRow({ id: 7, rebalanced_from_model: 'P1S', rebalanced_at: '2026-09-10T10:05:00Z', target_model: 'A1MINI' })] });
    vi.spyOn(api, 'rebalanceAutoQueueItems').mockResolvedValue({
      converted: 0, created: 0, cancelled: 0, moved_parts: 0, skipped: [{ item_id: 7, reason: 'no_faster_model' }],
    });
    const user = userEvent.setup();
    render(<QueueNewPage />);
    expect(await screen.findByText('← P1S')).toBeInTheDocument();
    await user.click(getByHint('Rebalance'));
    expect(await screen.findByText('No other model would finish it sooner')).toBeInTheDocument();
  });

  it('stand in the order the distributor places them with shortest job first', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ queue_shortest_first: true } as never);
    serve({ auto: [
      routerRow({ id: 1, position: 1, print_time_seconds: 9000, library_file_name: 'long.3mf', project_id: null }),
      routerRow({ id: 2, position: 2, print_time_seconds: 600, library_file_name: 'short.3mf', project_id: null }),
      routerRow({ id: 3, position: 3, print_time_seconds: null, library_file_name: 'unknown.3mf', project_id: null }),
    ] });
    render(<QueueNewPage />);
    await waitFor(() => {
      const names = screen.getAllByText(/^(long|short|unknown)\.3mf$/).map((el) => el.textContent);
      expect(names).toEqual(['short.3mf', 'long.3mf', 'unknown.3mf']);
    });
  });

  it('carry an anchor and the count with the printer for a returned job', async () => {
    serve({ auto: [routerRow({ id: 27, unsent_return_count: 1, unsent_return_printer: 'P1P Workshop', library_file_name: 'part.3mf' })] });
    render(<QueueNewPage />);
    const badge = await screen.findByText('Returned after a refused upload on P1P Workshop (1 of 2)');
    expect(badge.closest('#auto-job-27')).toBeVisible();
  });

  it('retry a job whose file failed without assigning or duplicating it', async () => {
    const failed = routerRow({ id: 71, status: 'failed', waiting_reason: 'Restore access to the file', batch_id: null });
    serve({ auto: [failed] });
    const retry = vi.spyOn(api, 'retryAutoQueue').mockResolvedValue({ ...failed, status: 'pending', waiting_reason: null });
    const assign = vi.spyOn(api, 'assignAutoQueueNow');
    const user = userEvent.setup();
    render(<QueueNewPage />);
    expect(await screen.findByText(/Restore access to the file/)).toBeInTheDocument();
    await user.click(getByHint('Retry'));
    await waitFor(() => expect(retry).toHaveBeenCalledWith(71));
    expect(assign).not.toHaveBeenCalled();
  });

  it('keep a failed copy visible beside a pending copy of the same batch', async () => {
    serve({ auto: [
      routerRow({ id: 1, batch_id: 'mixed', status: 'pending' }),
      routerRow({ id: 2, batch_id: 'mixed', status: 'failed', waiting_reason: 'File unavailable' }),
    ] });
    render(<QueueNewPage />);
    expect(await screen.findByText(/File unavailable/)).toBeInTheDocument();
    expect(getByHint('Retry')).toBeInTheDocument();
    expect(getByHint('Assign now')).toBeInTheDocument();
  });

  it('mark a job that keeps its own copy, and one whose copy is still being saved', async () => {
    serve({ auto: [
      routerRow({ id: 11, source_storage: 'ready' }),
      routerRow({ id: 12, source_storage: 'preparing', library_file_name: 'other.3mf' }),
    ] });
    render(<QueueNewPage />);
    expect(await findByHint('File saved for the queue – this job prints its own copy and no longer needs the original.'))
      .toBeInTheDocument();
    expect(getByHint('Saving a copy of the file for the queue. The job waits here until the copy is finished.'))
      .toBeInTheDocument();
  });
});

describe('adding to the AutoQueue from the library: the order a routed print is filed under', () => {
  const CANDIDATE: OrderCandidate = {
    project_id: 4, project_code: 'OR-0004', project_name: 'Kickstarter batch', project_line_id: 9, product_id: 2,
    product_name: 'Desk Lamp', outstanding_prints: 5, priority: 2, deadline: null, created_at: '2026-09-01T10:14:02',
    line_material: null, line_mode: 'product', line_configuration: { choices: [], changed_parts: [] },
  };
  const FILE = {
    id: 5, folder_id: null, product_ids: [], is_external: false, filename: 'lamp.gcode.3mf', file_type: '3mf',
    file_tags: ['gcode', '3mf'], file_size: 1024, thumbnail_path: null, duplicate_count: 0, created_at: '2026-08-01T00:00:00Z',
    fs_modified_at: null, print_name: null, sliced_for_model: 'P1S',
  } as unknown as LibraryFileListItem;
  const GROUPING: LibraryGroupingMetadata = {
    file_id: 5, filename: 'lamp.gcode.3mf', sliced_for_model: 'P1S', nozzle_diameter: 0.4, bed_type: 'textured_plate',
    plates: [{ index: 1, filament_types: [], bed_type: 'textured_plate' }],
  };

  beforeEach(() => {
    openAt('/queue?view=printer');
    serve();
    vi.spyOn(api, 'getLibraryFolders').mockResolvedValue([]);
    vi.spyOn(api, 'getLibraryFiles').mockResolvedValue([FILE]);
    vi.spyOn(api, 'getLibraryGroupingMetadata').mockResolvedValue([GROUPING]);
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/library/files/:id', () => HttpResponse.json({ id: 5, filename: 'lamp.gcode.3mf', file_tags: ['gcode', '3mf', 'sliced'] })),
      http.get('/api/v1/library/files/:id/plates', () => HttpResponse.json({ is_multi_plate: false, plates: [] })),
      http.get('/api/v1/library/files/:id/filament-requirements', () => HttpResponse.json({ filaments: [] })),
      http.get('/api/v1/library/files/:id/order-candidates', () => HttpResponse.json([CANDIDATE])),
    );
  });

  async function openTheDialog(user: ReturnType<typeof userEvent.setup>) {
    render(<QueueNewPage />);
    await waitFor(() => expect(document.getElementById('auto-queue')).not.toBeNull());
    await user.click(getByHint('Load from library', document.getElementById('auto-queue')!));
    await user.click(await screen.findByText('lamp.gcode.3mf'));
    await user.click(screen.getByRole('button', { name: 'Add to queue' }));
  }

  it('asks the order question and sends both ids to the router', async () => {
    const add = vi.spyOn(api, 'addToAutoQueue').mockResolvedValue({ id: 1 } as never);
    const user = userEvent.setup();
    await openTheDialog(user);
    const field = (await screen.findByLabelText('Order')) as HTMLSelectElement;
    await waitFor(() => expect(field.value).toBe('4:9'));
    await user.click(screen.getByRole('button', { name: /^add to queue$/i }));
    await waitFor(() => expect(add).toHaveBeenCalledWith(expect.objectContaining({ project_id: 4, project_line_id: 9 })));
  });

  it('lets the operator refuse the order the field proposed', async () => {
    const add = vi.spyOn(api, 'addToAutoQueue').mockResolvedValue({ id: 1 } as never);
    const user = userEvent.setup();
    await openTheDialog(user);
    const field = (await screen.findByLabelText('Order')) as HTMLSelectElement;
    await waitFor(() => expect(field.value).toBe('4:9'));
    await user.selectOptions(field, '');
    await user.click(screen.getByRole('button', { name: /^add to queue$/i }));
    await waitFor(() => expect(add).toHaveBeenCalled());
    expect(add.mock.calls[0][0]).toMatchObject({ project_id: undefined, project_line_id: null });
  });

  it('says nothing was queued, and to try again, when the queue is already saving files', async () => {
    vi.spyOn(api, 'addToAutoQueue').mockRejectedValue(new ApiError('server text for source_copy_busy', 503, 'source_copy_busy'));
    const user = userEvent.setup();
    await openTheDialog(user);
    await user.click(screen.getByRole('button', { name: /^add to queue$/i }));
    expect(await screen.findByText('Nothing was added to the queue. The queue is already saving other files – try again in a moment.'))
      .toBeInTheDocument();
  });
});

describe('a printer job’s filaments', () => {
  // upstream #3742: the row says what to load – each filament as its material and its colour by name.
  it('name each filament as its material and its colour', async () => {
    serve({ rows: { pending: [job(501, 1, 'lamp.3mf', {
      filament_type: 'PLA, PETG', filament_color: '#FFFFFF,#FF0000',
      filaments: [{ type: 'PLA', color: '#FFFFFF' }, { type: 'PETG', color: 'FF0000FF' }],
    })] } });
    render(<QueueNewPage />);
    expect(await screen.findByText(`PLA · ${getColorName('#FFFFFF', 'PLA')}`)).toBeInTheDocument();
    expect(screen.getByText(`PETG · ${getColorName('#FF0000', 'PETG')}`)).toBeInTheDocument();
    expect(screen.queryByText('PLA, PETG')).toBeNull();
  });

  it('keep the file’s description when the plate’s filaments are not known', async () => {
    serve({ rows: { pending: [job(502, 1, 'lamp.3mf', { filament_type: 'PLA', filament_color: '#FFFFFF', filaments: null })] } });
    render(<QueueNewPage />);
    expect(await screen.findByText('PLA')).toBeInTheDocument();
  });
});

describe('a job below the queue keeps its stored file', () => {
  it('says a failed row holds its file on purpose until it is removed', async () => {
    serve({ rows: { failed: [job(301, 1, 'failed-one.3mf', { status: 'failed', error_message: 'Printer offline', source_storage: 'ready' })] } });
    render(<QueueNewPage />);
    expect(await findByHint(/The stored file stays with this job until you remove it from the queue\./)).toBeInTheDocument();
  });

  it('does not claim a stored file on a failed row that has none', async () => {
    serve({ rows: { failed: [
      job(401, 1, 'old-failed.3mf', { status: 'failed', source_storage: 'legacy' }),
      job(402, 1, 'lost-failed.3mf', { status: 'failed', source_storage: 'broken' }),
    ] } });
    render(<QueueNewPage />);
    expect(await screen.findByLabelText('Uses the original')).toBeInTheDocument();
    expect(screen.getByLabelText('Saved copy lost')).toBeInTheDocument();
    expect(queryByHint(/The stored file stays with this job/)).toBeNull();
  });
});

describe('a finished print’s plate answer on the page', () => {
  const waitingPrint = {
    archive_id: 9, gate_token: 'gate-9', print_name: 'Done', status: 'completed', quantity: 2, defective_count: 0,
    parts: [{ id: 21, name: 'lid', name_key: 'lid', quantity: 2, defective: 0 }],
  };
  function serveFinished() {
    const posted: { clear: unknown; clearCalls: number; repeats: number } = { clear: null, clearCalls: 0, repeats: 0 };
    serve();
    server.use(
      http.get('/api/v1/printers/:id/status', () => HttpResponse.json({
        connected: true, state: 'FINISH', progress: 100, layer_num: 0, total_layers: 0, temperatures: { nozzle: 25, bed: 25, chamber: 25 },
        remaining_time: 0, filename: null, wifi_signal: -50, vt_tray: [], awaiting_plate_clear: true, repeat_available: true,
      })),
      http.get('/api/v1/printers/:id/waiting-print', () => HttpResponse.json(waitingPrint)),
      http.post('/api/v1/printers/:id/clear-plate', async ({ request }) => {
        const text = await request.text();
        posted.clearCalls += 1;
        posted.clear = text ? JSON.parse(text) : null;
        return HttpResponse.json({ success: true, message: 'Plate cleared', ledger_refused_parts: 0 });
      }),
      http.post('/api/v1/printers/:id/repeat-print', async () => {
        posted.repeats += 1;
        await new Promise((r) => setTimeout(r, 50));
        return HttpResponse.json({ success: true, item_id: 11, ledger_refused_parts: 0 });
      }),
    );
    return posted;
  }

  it('offers the defects row with the pair', async () => {
    serveFinished();
    render(<QueueNewPage />);
    expect(await screen.findByTestId('plate-defects-toggle', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Clear plate/i })).toBeInTheDocument();
  });

  it('a touched counter travels in the clear-plate body', async () => {
    const posted = serveFinished();
    render(<QueueNewPage />);
    fireEvent.click(await screen.findByTestId('plate-defects-toggle', {}, { timeout: 5000 }));
    fireEvent.change(await screen.findByTestId('part-defective-21'), { target: { value: '1' } });
    fireEvent.click(screen.getByRole('button', { name: /Clear plate/i }));
    await waitFor(() => expect(posted.clear).toEqual({
      expected_archive_id: 9, expected_gate_token: 'gate-9', defects: { parts: [{ id: 21, defective: 1 }] },
    }));
  });

  it('an untouched row sends the run it shows but no defects', async () => {
    const posted = serveFinished();
    render(<QueueNewPage />);
    await screen.findByTestId('plate-defects-toggle', {}, { timeout: 5000 });
    fireEvent.click(screen.getByRole('button', { name: /Clear plate/i }));
    await waitFor(() => expect(posted.clearCalls).toBe(1));
    expect(posted.clear).toEqual({ expected_archive_id: 9, expected_gate_token: 'gate-9' });
  });

  it('a double press repeats once', async () => {
    const posted = serveFinished();
    render(<QueueNewPage />);
    const repeat = await screen.findByRole('button', { name: /Repeat/ }, { timeout: 5000 });
    await waitFor(() => expect(repeat).toBeEnabled());
    fireEvent.click(repeat);
    fireEvent.click(repeat);
    await new Promise((r) => setTimeout(r, 150));
    expect(posted.repeats).toBe(1);
  });
});

describe('a batch action names the printer queue it is started from', () => {
  let batchCalls: URL[];
  beforeEach(() => {
    batchCalls = [];
    openAt('/queue?view=printer');
    serve({
      queues: [queue(7, 'A1-07')],
      rows: { pending: [1, 2].map((id) => job(id, 7, 'Bracket.3mf', { batch_id: 'shared-batch', archive_id: 40 + id })) },
    });
    const record = (body: object) => async ({ request }: { request: Request }) => {
      batchCalls.push(new URL(request.url));
      return HttpResponse.json(body);
    };
    server.use(
      http.post('/api/v1/queue/batch/:batchId/cancel', record({ cancelled: 2, batch_id: 'shared-batch', queue_id: 7 })),
      http.post('/api/v1/queue/batch/:batchId/ungroup', record({ ungrouped: 2, batch_id: 'shared-batch', queue_id: 7 })),
      http.post('/api/v1/queue/batch/:batchId/clone', record({ cloned: 2, scope: 'batch', source_batch_id: 'shared-batch', new_batch_id: 'b2', queue_id: 7 })),
    );
  });

  it.each([
    ['Ungroup batch', '/api/v1/queue/batch/shared-batch/ungroup'],
    ['Clone entire batch', '/api/v1/queue/batch/shared-batch/clone'],
  ])('«%s» acts on the section’s own queue', async (label, path) => {
    render(<QueueNewPage />);
    fireEvent.click(await findByHint(label));
    await waitFor(() => expect(batchCalls).toHaveLength(1));
    expect(batchCalls[0].pathname).toBe(path);
    expect(batchCalls[0].searchParams.get('queue_id')).toBe('7');
  });

  it('«Cancel entire batch» asks, then acts on the section’s own queue', async () => {
    render(<QueueNewPage />);
    fireEvent.click(await findByHint('Cancel entire batch'));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel all 2 copies' }));
    await waitFor(() => expect(batchCalls).toHaveLength(1));
    expect(batchCalls[0].pathname).toBe('/api/v1/queue/batch/shared-batch/cancel');
    expect(batchCalls[0].searchParams.get('queue_id')).toBe('7');
  });

  it('shows the server’s sentence when a batch still spans queues', async () => {
    server.use(http.post('/api/v1/queue/batch/:batchId/ungroup', () => HttpResponse.json(
      { detail: { error: 'batch_spans_queues', message: 'This batch has jobs in several printer queues. Choose the printer queue to act on.' } },
      { status: 409 },
    )));
    render(<QueueNewPage />);
    fireEvent.click(await findByHint('Ungroup batch'));
    expect(await screen.findByText('This batch has jobs in several printer queues. Choose the printer queue to act on.')).toBeInTheDocument();
  });
});

it('tells a skip the scheduler overtook in words, not as its code', async () => {
  serve({ rows: { pending: [job(5, 1, 'solo.3mf')] } });
  server.use(http.post('/api/v1/queue/:id/skip', () => HttpResponse.json({ detail: 'recovery_changed' }, { status: 409 })));
  render(<QueueNewPage />);
  fireEvent.click(await findByHint('More'));
  fireEvent.click(await screen.findByText('Skip'));
  expect(await screen.findByText(/changed before it could be skipped/)).toBeInTheDocument();
  expect(screen.queryByText('recovery_changed')).not.toBeInTheDocument();
});

describe('the printers the page shows, and how', () => {
  const lab = { ...queue(1, 'X1 Carbon'), printer_location: { id: 1, name: 'Lab', parent_id: null, path: 'Lab' },
    printer_tags: [{ id: 7, name: 'Phase 1', color: '#ff0000' }] };
  const office = { ...queue(2, 'P1S Office'), printer_location: { id: 2, name: 'Office', parent_id: null, path: 'Office' } };
  beforeEach(() => {
    server.use(http.get('/api/v1/printer-locations', () => HttpResponse.json({ locations: [
      { id: 1, name: 'Lab', parent_id: null, path: 'Lab', depth: 1, printer_count: 1, sensor_count: 0, queued_count: 0 },
      { id: 2, name: 'Office', parent_id: null, path: 'Office', depth: 1, printer_count: 1, sensor_count: 0, queued_count: 0 },
    ] })));
  });

  it('narrows to the picked place by its id', async () => {
    serve({ queues: [lab, office] as never });
    openAt('/queue?view=printer');
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('X1 Carbon');
    expect(screen.getByText('P1S Office')).toBeInTheDocument();
    const select = [...document.querySelectorAll('select')].find((candidate) =>
      [...candidate.options].some((option) => option.value === '1'))!;
    await user.selectOptions(select, '1');
    await waitFor(() => expect(screen.queryByText('P1S Office')).not.toBeInTheDocument());
    expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
  });

  it('groups the sections under their tags, «No tag» last, with the tag colour on the dot', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ printerSort: 'tag' }));
    serve({ queues: [lab, office] as never });
    openAt('/queue?view=printer');
    const { container } = render(<QueueNewPage />);
    await screen.findByText('No tag');
    const headings = [...container.querySelectorAll('h2')].map((heading) => heading.textContent);
    expect(headings.indexOf('Phase 1(1)')).toBeGreaterThanOrEqual(0);
    expect(headings.indexOf('Phase 1(1)')).toBeLessThan(headings.indexOf('No tag(1)'));
    expect(screen.getByText('Phase 1', { selector: 'h2 *, h2' }).closest('h2')!.querySelector('span'))
      .toHaveStyle({ backgroundColor: '#ff0000' });
  });

  it('offers both ETA orders, under the Printers page’s names', async () => {
    serve({ queues: [lab, office] as never });
    openAt('/queue?view=printer');
    render(<QueueNewPage />);
    await screen.findByText('X1 Carbon');
    const select = [...document.querySelectorAll('select')].find((candidate) =>
      [...candidate.options].some((option) => option.value === 'freeAt'))!;
    expect([...select.options].find((option) => option.value === 'eta')?.text).toBe('ETA (job)');
    expect([...select.options].find((option) => option.value === 'freeAt')?.text).toBe('ETA (queue)');
  });

  it.each(['RUNNING', 'PAUSE'])('shows the running print’s filament use while %s', async (state) => {
    const live = { connected: true, state, subtask_name: 'Current print', progress: 50, remaining_time: 10,
      layer_num: 100, total_layers: 200, current_archive_id: 6 };
    serve({ queues: [queue(2, 'P1S')], rows: { printing: [job(30, 2, 'Current print', { status: 'printing' })] } });
    server.use(
      http.get('/api/v1/printers/2/status', () => HttpResponse.json(live)),
      http.get('/api/v1/printers/2/usage-projection', () => HttpResponse.json({
        active: true, archive_id: 6, slots: [{ slot_id: 1, consumed_g: 18, estimate_g: 344 }],
      })),
    );
    render(<QueueNewPage />);
    const usage = await screen.findByTestId('usage-projection', {}, { timeout: 5000 });
    expect(usage).toHaveTextContent('18');
    expect(usage).toHaveTextContent('344');
  });
});

describe('a farm of a hundred printers', () => {
  const fleet = Array.from({ length: 50 }, (_, index) => queue(index + 1, `Farm queue ${index + 1}`));

  it('draws its sections through the window-scrolled virtual list', async () => {
    serve({ queues: fleet });
    openAt('/queue?view=printer');
    render(<QueueNewPage />);
    await screen.findByText('Farm queue 1');
    // jsdom measures every block at zero height, so all of them fit: that the list is the virtual one is the claim.
    await waitFor(() => expect(screen.getAllByTestId('queue-sections-row').length).toBeGreaterThan(0));
  });

  it('reads every printer’s status in one batch', async () => {
    let batches = 0;
    serve({ queues: fleet });
    server.use(http.get('/api/v1/printers/status/batch', ({ request }) => {
      // An earlier test may leave a status read queued in the module batcher: count this fleet's only.
      if (new URL(request.url).searchParams.getAll('ids').length === fleet.length) batches++;
      return HttpResponse.json(Object.fromEntries(fleet.map((row) => [row.printer_id, { connected: true, state: 'IDLE' }])));
    }));
    openAt('/queue?view=printer');
    render(<QueueNewPage />);
    await screen.findByText('Farm queue 1');
    await waitFor(() => expect(batches).toBe(1));
  });
});

describe('cloning jobs (#3441, #3440)', () => {
  let calls: string[];
  beforeEach(() => {
    calls = [];
    const record = async ({ request }: { request: Request }) => {
      const url = new URL(request.url);
      calls.push(url.pathname + url.search);
      return HttpResponse.json({});
    };
    server.use(
      http.post('/api/v1/queue/:id/clone', record),
      http.post('/api/v1/auto-queue/:id/clone', record),
    );
  });

  it('copies the print running now into its printer’s queue', async () => {
    serve({ queues: [queue(2, 'P1S')], rows: { printing: [job(30, 2, 'Current print', { status: 'printing' })] } });
    render(<QueueNewPage />);
    fireEvent.click(await findByHint('Clone'));
    await waitFor(() => expect(calls).toEqual(['/api/v1/queue/30/clone?scope=single']));
  });

  it('copies a waiting AutoQueue job, and offers no copy of a failed one', async () => {
    serve({
      auto: [
        routerRow({ id: 1, project_id: null, project_line_id: null }),
        routerRow({ id: 2, status: 'failed', project_id: null, project_line_id: null, library_file_name: 'failed.gcode.3mf' }),
      ],
    });
    render(<QueueNewPage />);
    await screen.findByText('failed.gcode.3mf');
    const clones = await findAllByHint('Clone');
    expect(clones).toHaveLength(1);
    fireEvent.click(clones[0]);
    await waitFor(() => expect(calls).toEqual(['/api/v1/auto-queue/1/clone']));
  });

  it('«Clone selected» copies each job into its own queue, in its queue’s order, with one toast', async () => {
    serve({
      queues: [queue(7, 'A1-07')],
      rows: { pending: [job(1, 7, 'First.3mf'), job(2, 7, 'Second.3mf')] },
      auto: [routerRow({ id: 5, position: 3, project_id: null, project_line_id: null })],
    });
    render(<QueueNewPage />);
    await screen.findByText('Second.3mf');
    const selects = await findAllByHint('Select for grouping');
    expect(selects).toHaveLength(3);
    for (const button of [...selects].reverse()) fireEvent.click(button);
    fireEvent.click(await screen.findByTestId('queue-selection-clone'));
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls).toEqual(['/api/v1/queue/1/clone?scope=single', '/api/v1/queue/2/clone?scope=single', '/api/v1/auto-queue/5/clone']);
    expect(await screen.findByText('Jobs cloned: 3')).toBeInTheDocument();
    expect(screen.queryByTestId('queue-selection-clone')).not.toBeInTheDocument();
  });

  it('says how many were cloned and why one was not', async () => {
    serve({ queues: [queue(7, 'A1-07')], rows: { pending: [job(1, 7, 'First.3mf'), job(2, 7, 'Second.3mf')] } });
    server.use(http.post('/api/v1/queue/2/clone', () => HttpResponse.json({ detail: 'The source file is missing.' }, { status: 422 })));
    render(<QueueNewPage />);
    await screen.findByText('Second.3mf');
    for (const button of await findAllByHint('Select for grouping')) fireEvent.click(button);
    fireEvent.click(await screen.findByTestId('queue-selection-clone'));
    expect(await screen.findByText('Jobs cloned: 1 of 2 – The source file is missing.')).toBeInTheDocument();
    expect(calls).toEqual(['/api/v1/queue/1/clone?scope=single']);
  });
});

describe('job labels (m308, upstream #3847)', () => {
  let bulk: Record<string, unknown>[];
  let autoEdits: { id: string; body: Record<string, unknown> }[];
  beforeEach(() => {
    bulk = [];
    autoEdits = [];
    server.use(
      http.patch('/api/v1/queue/bulk', async ({ request }) => {
        const body = (await request.json()) as { item_ids: number[] };
        bulk.push(body);
        return HttpResponse.json({ updated_count: body.item_ids.length, skipped_count: 0, message: '' });
      }),
      http.put('/api/v1/auto-queue/:id', async ({ request, params }) => {
        autoEdits.push({ id: String(params.id), body: (await request.json()) as Record<string, unknown> });
        return HttpResponse.json(routerRow({ id: Number(params.id) }));
      }),
    );
  });

  it('shows a job\'s label beside its name, and the job search finds the job by it', async () => {
    serve({
      queues: [queue(7, 'A1-07')],
      rows: { pending: [job(1, 7, 'First.3mf', { label: 'Order #7652' }), job(2, 7, 'Second.3mf')] },
      auto: [routerRow({ id: 5, label: 'Order #7652', library_file_name: 'Auto.3mf', project_id: null, project_line_id: null })],
    });
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('Second.3mf');
    expect(await screen.findAllByTestId('queue-item-label')).toHaveLength(2);
    await user.click(screen.getByTestId('queue-search-mode-jobs'));
    await user.type(screen.getByRole('textbox', { name: 'Search jobs by name or label…' }), '7652');
    await waitFor(() => expect(screen.queryByText('Second.3mf')).not.toBeInTheDocument());
    expect(screen.getByText('First.3mf')).toBeInTheDocument();
    expect(screen.getByText('Auto.3mf')).toBeInTheDocument();
  });

  it('«Label» sets one label on the selected jobs: the printer rows in one edit, the AutoQueue\'s by its own', async () => {
    serve({
      queues: [queue(7, 'A1-07')],
      rows: { pending: [job(1, 7, 'First.3mf'), job(2, 7, 'Second.3mf')] },
      auto: [routerRow({ id: 5, position: 3, project_id: null, project_line_id: null })],
    });
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('Second.3mf');
    for (const button of await findAllByHint('Select for grouping')) fireEvent.click(button);
    fireEvent.click(await screen.findByTestId('queue-selection-label'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByTestId('queue-label-set')).toBeDisabled();
    await user.type(within(dialog).getByRole('textbox', { name: 'Label' }), '  Order #7652 ');
    await user.click(within(dialog).getByTestId('queue-label-set'));
    expect(await screen.findByText('Labels changed: 3')).toBeInTheDocument();
    expect(bulk).toEqual([{ item_ids: [1, 2], label: 'Order #7652' }]);
    expect(autoEdits).toEqual([{ id: '5', body: { label: 'Order #7652' } }]);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByTestId('queue-selection-label')).not.toBeInTheDocument();
  });

  it('«Remove» clears the label, and a job that took none is counted out', async () => {
    serve({ queues: [queue(7, 'A1-07')], rows: { pending: [job(1, 7, 'First.3mf', { label: 'Order #7652' }), job(2, 7, 'Second.3mf')] } });
    server.use(http.patch('/api/v1/queue/bulk', async ({ request }) => {
      bulk.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ updated_count: 1, skipped_count: 1, message: '' });
    }));
    render(<QueueNewPage />);
    await screen.findByText('Second.3mf');
    for (const button of await findAllByHint('Select for grouping')) fireEvent.click(button);
    fireEvent.click(await screen.findByTestId('queue-selection-label'));
    fireEvent.click(await screen.findByTestId('queue-label-clear'));
    expect(await screen.findByText('Labels changed: 1 of 2 – only a waiting job takes a label')).toBeInTheDocument();
    expect(bulk).toEqual([{ item_ids: [1, 2], label: null }]);
  });
});
