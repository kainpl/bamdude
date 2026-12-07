import type { TFunction } from 'i18next';
import { api, type Archive, type AutoQueueItem, type PrinterQueue, type PrinterStatus, type PrintQueueItem, type QueueTimeline, type StaggerState, type QueueTimelineBar, type UsageProjection, type WaitingPrint } from '../../api/client';

/**
 * A made-up farm load for trying the new queue page: real printers and settings, invented jobs.
 * Each job borrows a real archive's name, picture, time, filament and plate, so the rows read like
 * real ones. Nothing here is sent anywhere — the demo's commands change this state only.
 */
export interface DemoState {
  pending: PrintQueueItem[];
  printing: PrintQueueItem[];
  /** Printer jobs skipped, cancelled or failed: below their queue, waiting for a person. */
  failed: PrintQueueItem[];
  auto: AutoQueueItem[];
  /** Laid over the printers' real statuses: the made-up running prints, a printer shown offline. */
  statuses: Record<number, Partial<PrinterStatus>>;
  /**
   * Queues the farm would hold until Resume, by queue id: one halted by its failed print (``status='error'``),
   * one an operator paused (``is_paused``). Laid over the real queues, as their running state is.
   */
  halts: Record<number, QueueHalt>;
  nextId: number;
}

export interface QueueHalt {
  status?: 'error' | 'paused';
  is_paused?: boolean;
}

/** Far above any real row, so a demo row can never be mistaken for one. */
export const DEMO_ID_BASE = 900_000_000;

/**
 * The made-up print on a demo printer's plate: three parts to grade, so the defects row has something to
 * ask about. A failed run is not graded (the real rule), so its plate only asks to be cleared.
 */
export function demoWaitingPrint(archiveId: number | null, name: string, failedRun: boolean): WaitingPrint {
  const parts = [3, 2, 1].map((quantity, index) => ({
    id: DEMO_ID_BASE + 900 + index,
    name: `${name} · ${index + 1}`,
    name_key: `demo-part-${index + 1}`,
    quantity,
    defective: 0,
  }));
  return {
    archive_id: archiveId ?? 0,
    print_name: name,
    status: failedRun ? 'failed' : 'completed',
    quantity: parts.reduce((sum, part) => sum + part.quantity, 0),
    defective_count: 0,
    gate_token: null,
    parts,
    repeat_order_code: null,
    repeat_order_open: null,
    calibration: false,
  };
}

/** A borrowed archive with every mark a finished row can carry: a swap file, a swap hold, a result not checked. */
export function withDemoArchiveMarks(archive: Archive): Archive {
  const extra = archive.extra_data && typeof archive.extra_data === 'object' ? archive.extra_data : {};
  return {
    ...archive,
    swap_compatible: true,
    outcome_unchecked: true,
    extra_data: { ...extra, swap_hold: { cycle: 'started' } },
  };
}

interface Source {
  archive_id: number | null;
  archive_name: string;
  archive_thumbnail: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  filament_type: string | null;
  filament_color: string | null;
  sliced_for_model: string | null;
  bed_type: string | null;
  plate_id: number | null;
}

// Used only when the archive is empty.
const FALLBACK: Source[] = [
  ['Шестерня 32T.gcode.3mf', 6100, 29, 'PLA', '#F2F2F2', 'Textured PEI Plate'],
  ['Кронштейн М6.gcode.3mf', 2520, 14, 'PETG', '#000000', 'Textured PEI Plate'],
  ['Корпус датчика.gcode.3mf', 16800, 121, 'PETG', '#1E6BD6', 'Cool Plate'],
  ['Кришка корпусу.gcode.3mf', 7260, 38, 'PLA', '#000000', 'Textured PEI Plate'],
  ['Шайба 20 мм.gcode.3mf', 3600, 8, 'PLA', '#E0A800', 'Engineering Plate'],
  ['Логотип.gcode.3mf', 1800, 5, 'PLA', '#00AE42', 'Smooth PEI Plate'],
  ['Колба v3.gcode.3mf', null, null, 'PETG', '#9E9E9E', 'High Temp Plate'],
  ['Тримач кабелю.gcode.3mf', 4380, 22, 'ABS', '#C62828', 'Textured PEI Plate'],
].map(([name, seconds, grams, type, color, bed]) => ({
  archive_id: null,
  archive_name: name as string,
  archive_thumbnail: null,
  print_time_seconds: seconds as number | null,
  filament_used_grams: grams as number | null,
  filament_type: type as string,
  filament_color: color as string,
  sliced_for_model: null,
  bed_type: bed as string,
  plate_id: 1,
}));

function sourceOf(archive: Archive): Source {
  return {
    archive_id: archive.id,
    archive_name: archive.print_name || archive.filename,
    archive_thumbnail: archive.thumbnail_path,
    print_time_seconds: archive.print_time_seconds,
    filament_used_grams: archive.filament_used_grams,
    filament_type: archive.filament_type?.split(',')[0]?.trim() || null,
    filament_color: archive.filament_color?.split(',')[0]?.trim() || null,
    sliced_for_model: archive.sliced_for_model,
    bed_type: archive.bed_type,
    plate_id: archive.plate_index,
  };
}

export function buildDemo(queues: PrinterQueue[], archives: Archive[], now: number, t: TFunction): DemoState {
  // One job per distinct thing printed, the most recent first; the archive's own duplicates add nothing.
  const seen = new Set<string>();
  const sources: Source[] = [];
  for (const archive of archives) {
    const source = sourceOf(archive);
    if (seen.has(source.archive_name)) continue;
    seen.add(source.archive_name);
    sources.push(source);
  }
  if (sources.length === 0) sources.push(...FALLBACK);
  let cursor = 0;
  const pick = () => sources[cursor++ % sources.length];

  let nextId = DEMO_ID_BASE;
  let batchNo = 0;
  const pending: PrintQueueItem[] = [];
  const printing: PrintQueueItem[] = [];
  const failed: PrintQueueItem[] = [];
  const auto: AutoQueueItem[] = [];
  const statuses: Record<number, Partial<PrinterStatus>> = {};
  const reason = (key: string) => t(`queueNew.demo.reason.${key}`);

  const job = (queue: PrinterQueue, source: Source, position: number, extra: Partial<PrintQueueItem> = {}): PrintQueueItem => ({
    id: nextId++,
    queue_id: queue.id,
    printer_id: queue.printer_id,
    printer_name: queue.printer_name,
    archive_id: source.archive_id,
    archive_name: source.archive_name,
    archive_thumbnail: source.archive_thumbnail,
    library_file_id: null,
    position,
    origin: 'queue',
    status: 'pending',
    waiting_reason: null,
    scheduled_time: null,
    manual_start: false,
    auto_off_after: false,
    require_previous_success: false,
    ams_mapping: null,
    plate_id: source.plate_id,
    bed_levelling: 'auto',
    flow_cali: 'auto',
    layer_inspect: false,
    timelapse: false,
    use_ams: true,
    nozzle_offset_cali: 'auto',
    mesh_mode_fast_check: false,
    execute_swap_macros: false,
    swap_macro_events: null,
    selected_macro_ids: null,
    gcode_injection: false,
    preheat_override: 'inherit',
    preheat_chamber_target_override: null,
    started_at: null,
    completed_at: null,
    error_message: null,
    created_at: new Date(now).toISOString(),
    print_time_seconds: source.print_time_seconds,
    filament_used_grams: source.filament_used_grams,
    filament_type: source.filament_type,
    filament_color: source.filament_color,
    // Sliced for the printer it waits on, unless the archive says otherwise for a twist.
    sliced_for_model: queue.printer_model ?? source.sliced_for_model,
    bed_type: source.bed_type,
    source_storage: 'ready',
    source_thumbnail: false,
    batch_id: null,
    ...extra,
  } as PrintQueueItem);

  const batch = (queue: PrinterQueue, source: Source, count: number, from: number, extra: Partial<PrintQueueItem> = {}) => {
    const batchId = `demo-batch-${++batchNo}`;
    for (let i = 0; i < count; i++) pending.push(job(queue, source, from + i, { batch_id: batchId, ...extra }));
    return from + count;
  };

  const running = (queue: PrinterQueue, progress: number, paused = false) => {
    const source = pick();
    const seconds = source.print_time_seconds ?? 3 * 3600;
    const startedAt = now - (seconds * progress / 100) * 1000;
    printing.push(job(queue, source, 0, { status: 'printing', started_at: new Date(startedAt).toISOString(), source: 'bamdude_queue' }));
    const totalLayers = 120 + (queue.id % 7) * 40;
    statuses[queue.printer_id] = {
      connected: true,
      state: paused ? 'PAUSE' : 'RUNNING',
      progress,
      remaining_time: Math.max(1, Math.round(seconds * (100 - progress) / 100 / 60)),
      layer_num: Math.round(totalLayers * progress / 100),
      total_layers: totalLayers,
      subtask_name: source.archive_name.replace(/(\.gcode)?\.3mf$/i, ''),
      cover_url: null,
      awaiting_plate_clear: false,
    };
  };

  // A finished print whose plate waits for a person: its name and picture borrowed like a job's.
  const finished = (queue: PrinterQueue, failedRun: boolean, repeatable: boolean) => {
    const source = pick();
    statuses[queue.printer_id] = {
      connected: true,
      state: failedRun ? 'FAILED' : 'FINISH',
      progress: failedRun ? 63 : 100,
      remaining_time: null,
      awaiting_plate_clear: true,
      repeat_available: repeatable,
      subtask_name: source.archive_name.replace(/(\.gcode)?\.3mf$/i, ''),
      cover_url: source.archive_id != null && source.archive_thumbnail ? api.getArchiveThumbnail(source.archive_id) : null,
      // The archive it borrows, so the row shows that archive's facts.
      current_archive_id: source.archive_id,
    };
  };

  const ordered = [...queues].sort((a, b) =>
    (a.printer_name ?? '').localeCompare(b.printer_name ?? '', undefined, { numeric: true }) || a.id - b.id);
  ordered.forEach((queue, index) => {
    let position = 1;
    switch (index % 7) {
      case 0: // printing; a batch of three, then a single job
        running(queue, 42);
        position = batch(queue, pick(), 3, position);
        pending.push(job(queue, pick(), position++));
        break;
      case 1: // paused print; one job waits for a person, one for its time
        running(queue, 71, true);
        pending.push(job(queue, pick(), position++, { manual_start: true }));
        pending.push(job(queue, pick(), position++, { scheduled_time: new Date(now + 3 * 3600_000).toISOString() }));
        break;
      case 2: // finished, its plate waits for a person; a batch of four, a job without an estimate, one that ejects its plate
        finished(queue, false, true);
        position = batch(queue, pick(), 4, position);
        pending.push(job(queue, pick(), position++, { print_time_seconds: null }));
        pending.push(job(queue, pick(), position++, { auto_eject: true }));
        break;
      case 3: // printing; one job waits for a filament, one is still saving its file, one runs on the original
        running(queue, 8);
        pending.push(job(queue, pick(), position++, { waiting_reason: reason('color') }));
        pending.push(job(queue, pick(), position++, { source_storage: 'preparing' }));
        pending.push(job(queue, pick(), position++, { source_storage: 'legacy', sliced_for_model: 'A1 mini' }));
        break;
      case 4: // nothing queued; the first such printer failed its last print and holds the plate (no Repeat)
        if (index === 4) finished(queue, true, false);
        else statuses[queue.printer_id] = { connected: true, state: 'IDLE', progress: 0, remaining_time: null, awaiting_plate_clear: false };
        break;
      case 5: // about to finish, nothing queued after it
        running(queue, 94);
        break;
      default: // shown offline, its batch waits
        statuses[queue.printer_id] = { connected: false, state: null, awaiting_plate_clear: false };
        position = batch(queue, pick(), 2, position);
        break;
    }
  });

  // Failed jobs: one on the first printer, two different ones on the second, a batch of three on the third.
  const failure = (queue: PrinterQueue, source: Source, position: number, code: string, minutesAgo: number, extra: Partial<PrintQueueItem> = {}) =>
    failed.push(job(queue, source, position, {
      status: 'failed',
      error_code: code,
      error_message: t(`queueNew.demo.failure.${code}`),
      started_at: new Date(now - (minutesAgo + 40) * 60_000).toISOString(),
      completed_at: new Date(now - minutesAgo * 60_000).toISOString(),
      ...extra,
    }));
  if (ordered[0]) failure(ordered[0], pick(), 1, 'adhesionFailure', 25);
  if (ordered[1]) {
    failure(ordered[1], pick(), 1, 'cloggedNozzle', 90);
    failure(ordered[1], pick(), 2, 'dispatchUploadFailed', 12);
  }
  if (ordered[2]) {
    const source = pick();
    const batchId = `demo-batch-${++batchNo}`;
    for (let i = 0; i < 3; i++) failure(ordered[2], source, i + 1, 'filamentRunout', 60 - i * 15, { batch_id: batchId });
  }
  // Skipped and cancelled jobs: one skipped on the first printer, one cancelled on the second, a skipped and
  // a cancelled batch of two on the fourth — below the queued work, above the failed jobs.
  const parked = (queue: PrinterQueue, source: Source, position: number, status: 'skipped' | 'cancelled', extra: Partial<PrintQueueItem> = {}) =>
    failed.push(job(queue, source, position, {
      status,
      completed_at: status === 'cancelled' ? new Date(now - 35 * 60_000).toISOString() : null,
      ...extra,
    }));
  if (ordered[0]) parked(ordered[0], pick(), 20, 'skipped');
  if (ordered[1]) parked(ordered[1], pick(), 20, 'cancelled');
  if (ordered[3]) {
    const skippedSource = pick();
    const skippedBatch = `demo-batch-${++batchNo}`;
    for (let i = 0; i < 2; i++) parked(ordered[3], skippedSource, 20 + i, 'skipped', { batch_id: skippedBatch });
    const cancelledSource = pick();
    const cancelledBatch = `demo-batch-${++batchNo}`;
    for (let i = 0; i < 2; i++) parked(ordered[3], cancelledSource, 30 + i, 'cancelled', { batch_id: cancelledBatch });
  }

  const models = [...new Set(ordered.map((queue) => queue.printer_model).filter((model): model is string => !!model))];
  const model = (n: number) => models.length ? models[n % models.length] : null;
  let autoPosition = 1;
  const autoJob = (source: Source, extra: Partial<AutoQueueItem> = {}): AutoQueueItem => ({
    id: nextId++,
    archive_id: source.archive_id,
    archive_name: source.archive_name,
    archive_thumbnail: source.archive_thumbnail,
    library_file_id: null,
    project_id: null,
    project_line_id: null,
    target_model: model(0),
    target_location: null,
    target_location_id: null,
    required_filament_types: source.filament_type ? [source.filament_type] : null,
    filament_overrides: null,
    force_color_match: false,
    plate_id: source.plate_id,
    position: autoPosition++,
    scheduled_time: null,
    manual_start: false,
    auto_off_after: false,
    require_previous_success: false,
    bed_levelling: 'auto',
    flow_cali: 'auto',
    layer_inspect: false,
    timelapse: false,
    use_ams: true,
    mesh_mode_fast_check: false,
    execute_swap_macros: false,
    swap_macro_events: null,
    selected_macro_ids: null,
    status: 'pending',
    waiting_reason: null,
    assigned_to_item_id: null,
    assigned_at: null,
    cancelled_at: null,
    print_time_seconds: source.print_time_seconds,
    been_jumped: false,
    batch_id: null,
    source_storage: 'ready',
    created_at: new Date(now).toISOString(),
    created_by_id: null,
    ...extra,
  } as AutoQueueItem);

  const autoBatch = (source: Source, count: number, extra: Partial<AutoQueueItem> = {}) => {
    const batchId = `demo-batch-${++batchNo}`;
    for (let i = 0; i < count; i++) auto.push(autoJob(source, { batch_id: batchId, ...extra }));
  };
  autoBatch(pick(), 6, { waiting_reason: reason('busy') });
  auto.push(autoJob(pick(), {
    target_model: model(1), force_color_match: true, forced_filament_colors: { 1: '#000000' }, waiting_reason: reason('color'),
  }));
  auto.push(autoJob(pick(), {
    target_model: model(1), project_id: 1, project_line_id: 1, rebalanced_from_model: model(0), rebalanced_at: new Date(now - 3600_000).toISOString(),
  }));
  auto.push(autoJob(pick(), { auto_eject: true, failed_return_count: 1 }));
  auto.push(autoJob(pick(), { target_model: null, print_time_seconds: null, source_storage: 'preparing', waiting_reason: reason('waking') }));
  autoBatch(pick(), 3, { target_model: model(2) });
  auto.push(autoJob(pick(), { status: 'failed', source_storage: 'broken', waiting_reason: reason('source') }));

  // Held until Resume: the printer whose last print failed is halted by it (the farm's rule: a failed print stops
  // its queue), and an idle or offline printer is paused by its operator. Never a printer that runs a print.
  const halts: Record<number, QueueHalt> = {};
  const idleAt = (cases: number[]) => ordered.filter((_, index) => cases.includes(index % 7));
  const faulted = idleAt([4])[0] ?? idleAt([2])[0];
  if (faulted) halts[faulted.id] = { status: 'error' };
  const paused = idleAt([6, 4]).find((queue) => queue !== faulted);
  if (paused) halts[paused.id] = { is_paused: true };

  return { pending, printing, failed, auto, statuses, halts, nextId };
}

/**
 * The «filament so far» of a made-up print: its file's grams in proportion to its progress.
 * A file without its grams (a calibration, an old archive) is guessed from its time, about 12 g an hour.
 * Every other printer's print draws from two slots, so the per-slot line shows too.
 */
export function demoUsageProjection(item: PrintQueueItem, progress: number): UsageProjection {
  const known = item.filament_used_grams;
  const grams = known != null && known > 0 ? known : Math.max(5, ((item.print_time_seconds ?? 3 * 3600) / 3600) * 12);
  const type = item.filament_type ?? 'PLA';
  const color = item.filament_color ?? '#cccccc';
  const share = Math.min(100, Math.max(0, progress)) / 100;
  const parts = (item.printer_id ?? 0) % 2 === 0 ? [[1, 1]] : [[1, 0.7], [3, 0.3]];
  return {
    active: true,
    archive_id: item.archive_id ?? undefined,
    slots: parts.map(([slot, part]) => ({
      slot_id: slot,
      type,
      color,
      estimate_g: grams * part,
      consumed_g: grams * part * share,
    })),
  };
}

/**
 * The demo's timeline, made up on the page: the server's forecast knows nothing of made-up jobs. Each
 * printer prints its own rows back to back from now, and the pending AutoQueue jobs go, in their order,
 * to the soonest-free printer of their model — a picture of the non-stop forecast, not its rules.
 */
export function demoTimeline(
  queues: PrinterQueue[],
  state: DemoState,
  nowMs: number,
  hours: number,
): QueueTimeline {
  const horizon = nowMs + hours * 3600_000;
  const iso = (ms: number) => new Date(ms).toISOString();
  const bars: QueueTimelineBar[] = [];
  const undrawn: QueueTimeline['undrawn'] = [];
  const free = new Map<number, number>();
  const offline = (printerId: number) => state.statuses[printerId]?.connected === false;
  const bar = (printerId: number, start: number, seconds: number, ids: Partial<QueueTimelineBar>) => {
    const finish = start + seconds * 1000;
    if (start <= horizon) {
      bars.push({
        printer_id: printerId, start: iso(start), print_start: iso(start), finish: iso(finish),
        queue_item_id: null, auto_item_id: null, running: false, exact: true, ...ids,
      });
    }
    return finish;
  };
  for (const queue of queues) {
    let cursor = nowMs;
    const running = state.printing.find((row) => row.printer_id === queue.printer_id);
    if (running) {
      const started = running.started_at ? Date.parse(running.started_at) : nowMs;
      const finish = bar(queue.printer_id, started, running.print_time_seconds ?? 3600, { queue_item_id: running.id, running: true });
      cursor = Math.max(nowMs, finish);
    }
    const rows = state.pending
      .filter((row) => row.queue_id === queue.id)
      .sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
    for (const row of rows) {
      if (cursor > horizon) {
        undrawn.push({ state: 'later', printer_id: queue.printer_id, queue_item_id: row.id, auto_item_id: null });
        continue;
      }
      cursor = bar(queue.printer_id, cursor, row.print_time_seconds ?? 3600, { queue_item_id: row.id });
    }
    free.set(queue.printer_id, cursor);
  }
  const model = (value: string | null | undefined) => (value ?? '').toLowerCase().replace(/\s+/g, '');
  const jobs = state.auto.filter((job) => job.status === 'pending').sort((a, b) => a.position - b.position);
  for (const job of jobs) {
    const fits = queues.filter((queue) => !offline(queue.printer_id) && model(queue.printer_model) === model(job.target_model));
    if (fits.length === 0) {
      undrawn.push({ state: 'unplaced', printer_id: null, queue_item_id: null, auto_item_id: job.id });
      continue;
    }
    const target = fits.reduce((best, queue) => ((free.get(queue.printer_id) ?? nowMs) < (free.get(best.printer_id) ?? nowMs) ? queue : best));
    const start = free.get(target.printer_id) ?? nowMs;
    if (start > horizon) {
      undrawn.push({ state: 'later', printer_id: target.printer_id, queue_item_id: null, auto_item_id: job.id });
      continue;
    }
    free.set(target.printer_id, bar(target.printer_id, start, job.print_time_seconds ?? 3600, { auto_item_id: job.id }));
  }
  return {
    now: iso(nowMs), horizon_seconds: hours * 3600, bars, undrawn, too_large: false,
    assumptions: ['plate_cleared_at_once', 'no_operator_hours', 'manual_start_pressed'],
  };
}

/**
 * The demo's staggered start: the printers dealt into three made-up phases of two slots each, the
 * demo's running prints holding the slots — so the strip can be seen without switching the stagger on.
 */
export function demoStagger(queues: PrinterQueue[], state: DemoState, phase: (n: number) => string): StaggerState {
  const colors = ['#f59e0b', '#3b82f6', '#a855f7'];
  const groups = colors.map((color, index) => {
    const members = queues.filter((_, at) => at % colors.length === index);
    const slots = members
      .filter((queue) => state.printing.some((row) => row.printer_id === queue.printer_id))
      .slice(0, 2)
      .map((queue, at) => ({
        printer_id: queue.printer_id,
        printer_name: queue.printer_name ?? `#${queue.printer_id}`,
        started_at: 0,
        temp_reached_at: at === 0 ? 1 : null,
        state: at === 0 ? ('interval_wait' as const) : ('heating' as const),
        seconds_to_free: 90 + 75 * (index + at),
        interval_seconds: 300,
        wildcard: false,
      }));
    return {
      tag_id: index + 1,
      location_id: null,
      label: phase(index + 1),
      color,
      cap: 2,
      occupied: slots.length,
      free_slots: 2 - slots.length,
      next_free_in_seconds: slots.length ? Math.min(...slots.map((slot) => slot.seconds_to_free)) : null,
      slots,
    };
  });
  return {
    enabled: true, concurrent: 2, interval_minutes: 5, wait_for_bed: true,
    split: { by_tags: true, by_location: false }, groups,
  };
}
