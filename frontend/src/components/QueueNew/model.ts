import type { AutoQueueItem, PrinterQueue, PrinterStatus, PrintQueueItem } from '../../api/client';
import { compareAutoQueueOrder } from '../../utils/autoQueueOrder';

/** Which queue a row lives in: a printer's queue (by its id) or the AutoQueue. */
export type Lane = number | 'auto';

/** Why a printer's queue will not start anything now. */
export type BlockReason = 'offline' | 'paused' | 'error' | 'plate';

export interface PrinterRow {
  kind: 'printer';
  key: string;
  lane: number;
  item: PrintQueueItem;
  queue: PrinterQueue | undefined;
  status: PrinterStatus | undefined;
  /** Expected start / finish (ms); null when the row does not start on its own or the chain before it is unknown. */
  startMs: number | null;
  endMs: number | null;
  /** The row waits for a person or a reason (manual start, a waiting reason). */
  held: boolean;
  blocked: BlockReason | null;
  /** The copies of its batch in its lane, when batches are not grouped: its tag names them. */
  copies?: number;
}

export interface AutoRow {
  kind: 'auto';
  key: string;
  lane: 'auto';
  item: AutoQueueItem;
  /** The copies of its batch in the AutoQueue, when batches are not grouped. */
  copies?: number;
}

export type Row = PrinterRow | AutoRow;

/** A print running on a printer now: shown above its queue, never selected, dragged or reordered. */
export interface ActiveRow {
  kind: 'active';
  key: string;
  lane: number;
  item: PrintQueueItem;
  queue: PrinterQueue;
  status: PrinterStatus | undefined;
  /** Expected finish (ms) from the printer's remaining time; null when it reports none. */
  endMs: number | null;
}

/**
 * A printer's last print, done or failed, while the printer holds its plate for a person: shown first among
 * the running prints, with the plate's answer. Not queued work: never selected, dragged or reordered.
 */
export interface FinishedRow {
  kind: 'finished';
  key: string;
  lane: number;
  queue: PrinterQueue;
  status: PrinterStatus;
  /** The print ended in a failure, not a finish. */
  failed: boolean;
}

/**
 * A printer's job that did not print — skipped, cancelled or failed: it waits below the queue for a person to
 * take it back or remove it. Its ``item.status`` says which.
 */
export interface FailedRow {
  kind: 'failed';
  key: string;
  lane: number;
  item: PrintQueueItem;
  queue: PrinterQueue;
  /** The copies of its batch on its printer in the same state, when batches are not grouped. */
  copies?: number;
}

/** Consecutive copies of one batch in one state, folded like a batch of waiting ones. */
export interface FailedGroup {
  kind: 'failedGroup';
  key: string;
  lane: number;
  batchId: string;
  rows: FailedRow[];
}

export type FailedEntry = FailedRow | FailedGroup;

export interface Group {
  kind: 'group';
  key: string;
  lane: Lane;
  batchId: string;
  rows: Row[];
  accent: string;
}

export type Entry = Row | Group;

export interface Section {
  lane: Lane;
  queue: PrinterQueue | undefined;
  /** The printer's finished print waiting for its plate, above everything. */
  finished: FinishedRow[];
  /** The printer's running print(s), above its queue. */
  active: ActiveRow[];
  /** Its skipped, cancelled and failed jobs, below its queue, in that order. */
  failed: FailedEntry[];
  entries: Entry[];
  rows: Row[];
}

// The old card's six batch hues (no green, no red), plus the AutoQueue's own green.
const BATCH_COLORS = ['#60a5fa', '#c084fc', '#fbbf24', '#2dd4bf', '#f472b6', '#22d3ee'];
export const AUTO_ACCENT = '#00ae42';
export const FAILED_ACCENT = '#ef4444';

/**
 * The states a job below its queue is in, top to bottom: under the queued work the ones a person most likely
 * takes back (skipped, then cancelled), the failed ones last.
 */
export const ISSUE_STATUSES = ['skipped', 'cancelled', 'failed'] as const;
export type IssueStatus = (typeof ISSUE_STATUSES)[number];
const issueRank = (status: string) => ISSUE_STATUSES.indexOf(status as IssueStatus);
export const entryStatus = (entry: FailedEntry): IssueStatus =>
  (entry.kind === 'failedGroup' ? entry.rows[0].item.status : entry.item.status) as IssueStatus;

export function batchAccent(batchId: string): string {
  let h = 5381;
  for (let i = 0; i < batchId.length; i++) h = ((h << 5) + h + batchId.charCodeAt(i)) | 0;
  return BATCH_COLORS[Math.abs(h) % BATCH_COLORS.length];
}

const BUSY_STATES = new Set(['RUNNING', 'PREPARE', 'PAUSE', 'SLICING']);

/**
 * The printer holds its plate for a person — the Printers page's rule: the gate is set and nothing runs.
 * In IDLE too: a printer powered off and on keeps the gate it had.
 */
function awaitsPlate(status: PrinterStatus | undefined): status is PrinterStatus {
  return !!status?.connected && !!status.awaiting_plate_clear && !BUSY_STATES.has(status.state ?? '');
}

function blockReason(queue: PrinterQueue | undefined, status: PrinterStatus | undefined): BlockReason | null {
  if (!status?.connected) return 'offline';
  if (queue?.is_paused || queue?.status === 'paused') return 'paused';
  if (queue?.status === 'error') return 'error';
  if (awaitsPlate(status)) return 'plate';
  return null;
}

/** A printer queue's pending rows in its own order, each with the time it is expected to start and finish. */
function printerRows(
  queue: PrinterQueue,
  items: PrintQueueItem[],
  status: PrinterStatus | undefined,
  busy: boolean,
  now: number,
): PrinterRow[] {
  const blocked = blockReason(queue, status);
  // The running print ends at its remaining time; an idle printer is free now. A busy printer
  // that reports no remaining time leaves the whole chain unknown.
  let cursor: number | null = busy
    ? status?.remaining_time != null ? now + status.remaining_time * 60_000 : null
    : now;
  return [...items]
    .sort((a, b) => a.position - b.position || a.id - b.id)
    .map((item) => {
      const held = item.manual_start || !!item.waiting_reason;
      let startMs: number | null = null;
      let endMs: number | null = null;
      if (!held && !blocked && cursor != null) {
        const scheduled = item.scheduled_time ? Date.parse(item.scheduled_time) : NaN;
        startMs = Number.isFinite(scheduled) && scheduled > cursor ? scheduled : cursor;
        const seconds = item.print_time_seconds ?? 0;
        if (seconds > 0) {
          endMs = startMs + seconds * 1000;
          cursor = endMs;
        } else {
          cursor = null;
        }
      }
      return {
        kind: 'printer' as const,
        key: `q${item.id}`,
        lane: queue.id,
        item,
        queue,
        status,
        startMs,
        endMs,
        held,
        blocked,
      };
    });
}

/**
 * Without grouping («Group batches» off) every copy is its own row, and a batched one carries how many
 * copies of its batch its lane holds — the tag that still says which rows belong together.
 */
function ungrouped<T extends { item: { batch_id?: string | null }; copies?: number }>(rows: T[]): T[] {
  const counts = new Map<string, number>();
  for (const row of rows) if (row.item.batch_id) counts.set(row.item.batch_id, (counts.get(row.item.batch_id) ?? 0) + 1);
  for (const row of rows) {
    const count = row.item.batch_id ? counts.get(row.item.batch_id) ?? 0 : 0;
    if (count > 1) row.copies = count;
  }
  return rows;
}

/** Consecutive copies of one batch become a group; a lone copy stays a row. Without grouping, rows only. */
function groupRuns(rows: Row[], sameRun: (a: Row, b: Row) => boolean, groupBatches: boolean): Entry[] {
  if (!groupBatches) return ungrouped(rows);
  const runs: Row[][] = [];
  for (const row of rows) {
    const last = runs[runs.length - 1];
    if (last && row.item.batch_id && sameRun(last[0], row)) last.push(row);
    else runs.push([row]);
  }
  return runs.map((run) => {
    if (run.length < 2) return run[0];
    const head = run[0];
    return {
      kind: 'group' as const,
      key: `g:${head.lane}:${head.item.id}`,
      lane: head.lane,
      batchId: head.item.batch_id!,
      rows: run,
      accent: head.kind === 'auto' ? AUTO_ACCENT : batchAccent(head.item.batch_id!),
    };
  });
}

const samePrinterBatch = (a: Row, b: Row) => a.item.batch_id === b.item.batch_id;

// The AutoQueue panel's own rule: a run breaks wherever the copies would read differently.
const sameAutoRun = (a: Row, b: Row) => {
  const x = a.item as AutoQueueItem;
  const y = b.item as AutoQueueItem;
  return x.batch_id === y.batch_id && !x.unsent_return_count && !y.unsent_return_count
    && x.status === y.status && x.waiting_reason === y.waiting_reason
    && x.failed_return_count === y.failed_return_count && x.return_refusal_code === y.return_refusal_code;
};

export function entryRows(entry: Entry): Row[] {
  return entry.kind === 'group' ? entry.rows : [entry];
}

export interface QueueModel {
  /** Printers with a running print or pending work (by name), the idle empty printers, then the AutoQueue — always last. */
  sections: Section[];
  /** Every finished print whose plate waits for a person (they come first: those printers stand still). */
  finished: FinishedRow[];
  /** Every running print, the one finishing first on top. */
  active: ActiveRow[];
  /** Every printer's skipped, cancelled and failed jobs: by state in that order, then by printer. */
  failed: FailedEntry[];
  /** The printers' queued work by expected start (held or blocked after it), then the AutoQueue. */
  list: Entry[];
  /** The printers' part of ``list``: the failed jobs go between it and the AutoQueue's part. */
  printerList: Entry[];
  /** The AutoQueue's part of ``list``. */
  autoList: Entry[];
  /** Every row, by its key. */
  rowByKey: Map<string, Row>;
  /** Each lane's rows in the order the lane itself keeps. */
  laneOrder: Map<Lane, Row[]>;
}

export function buildQueueModel({
  queues,
  pending,
  printing,
  failed = [],
  autoItems,
  statuses,
  shortestFirst,
  groupBatches = true,
  ordered = false,
  now,
}: {
  /** By printer name, unless ``ordered``: then the sections keep this order (the page's chosen sort). */
  queues: PrinterQueue[];
  pending: PrintQueueItem[];
  printing: PrintQueueItem[];
  /** The printers' skipped, cancelled and failed jobs (the farm's, or the demo's), shown below each queue. */
  failed?: PrintQueueItem[];
  autoItems: AutoQueueItem[];
  statuses: Map<number, PrinterStatus>;
  shortestFirst: boolean;
  /** The farm's «Group batches»: off, a batch's copies are rows of their own (and move alone). */
  groupBatches?: boolean;
  ordered?: boolean;
  now: number;
}): QueueModel {
  const byQueue = new Map<number, PrintQueueItem[]>();
  for (const item of pending) {
    if (item.status !== 'pending') continue;
    const list = byQueue.get(item.queue_id);
    if (list) list.push(item);
    else byQueue.set(item.queue_id, [item]);
  }
  const queueById = new Map(queues.map((queue) => [queue.id, queue]));
  const queueByPrinter = new Map(queues.map((queue) => [queue.printer_id, queue]));
  const activeByQueue = new Map<number, ActiveRow[]>();
  for (const item of printing) {
    const queue = queueById.get(item.queue_id) ?? (item.printer_id != null ? queueByPrinter.get(item.printer_id) : undefined);
    if (!queue) continue;
    const status = statuses.get(queue.printer_id);
    const remaining = status?.remaining_time;
    const row: ActiveRow = {
      kind: 'active',
      key: `p${queue.id}:${item.id}`,
      lane: queue.id,
      item,
      queue,
      status,
      endMs: remaining != null && remaining > 0 ? now + remaining * 60_000 : null,
    };
    const list = activeByQueue.get(queue.id);
    if (list) list.push(row);
    else activeByQueue.set(queue.id, [row]);
  }

  const failedByQueue = new Map<number, FailedEntry[]>();
  for (const queue of queues) {
    const rows: FailedRow[] = failed
      .filter((item) => item.queue_id === queue.id && issueRank(item.status) >= 0)
      .sort((a, b) => issueRank(a.status) - issueRank(b.status) || a.position - b.position || a.id - b.id)
      .map((item) => ({ kind: 'failed' as const, key: `f${item.id}`, lane: queue.id, item, queue }));
    if (rows.length === 0) continue;
    if (!groupBatches) {
      // A batch's copies are counted within their own state.
      for (const status of ISSUE_STATUSES) ungrouped(rows.filter((row) => row.item.status === status));
      failedByQueue.set(queue.id, rows);
      continue;
    }
    const entries: FailedEntry[] = [];
    for (const row of rows) {
      const last = entries[entries.length - 1];
      const lastBatch = last ? (last.kind === 'failedGroup' ? last.batchId : last.item.batch_id) : null;
      if (last && row.item.batch_id && lastBatch === row.item.batch_id && entryStatus(last) === row.item.status) {
        if (last.kind === 'failedGroup') last.rows.push(row);
        else entries[entries.length - 1] = { kind: 'failedGroup', key: `fg:${queue.id}:${last.item.id}`, lane: queue.id, batchId: row.item.batch_id, rows: [last, row] };
      } else {
        entries.push(row);
      }
    }
    failedByQueue.set(queue.id, entries);
  }

  const laneOrder = new Map<Lane, Row[]>();
  const sections: Section[] = [];

  const autoRows: AutoRow[] = [...autoItems]
    .filter((item) => item.status === 'pending' || item.status === 'failed')
    .sort((a, b) => compareAutoQueueOrder(a, b, shortestFirst) || a.id - b.id)
    .map((item) => ({ kind: 'auto' as const, key: `a${item.id}`, lane: 'auto' as const, item }));
  laneOrder.set('auto', autoRows);
  const autoEntries = groupRuns(autoRows, sameAutoRun, groupBatches);

  const printerEntries: Entry[] = [];
  const emptySections: Section[] = [];
  const sortedQueues = ordered ? queues : [...queues].sort((a, b) =>
    (a.printer_name ?? '').localeCompare(b.printer_name ?? '', undefined, { numeric: true }) || a.id - b.id);
  for (const queue of sortedQueues) {
    const items = byQueue.get(queue.id) ?? [];
    const active = activeByQueue.get(queue.id) ?? [];
    const queueFailed = failedByQueue.get(queue.id) ?? [];
    const status = statuses.get(queue.printer_id);
    const finished: FinishedRow[] = awaitsPlate(status)
      ? [{ kind: 'finished', key: `d${queue.id}`, lane: queue.id, queue, status, failed: status.state === 'FAILED' }]
      : [];
    if (items.length === 0 && active.length === 0 && queueFailed.length === 0 && finished.length === 0) {
      // Still a section: it is where a person adds work to this printer, pauses it or reads its problems.
      emptySections.push({ lane: queue.id, queue, finished: [], active: [], failed: [], entries: [], rows: [] });
      continue;
    }
    const busy = active.length > 0 || BUSY_STATES.has(status?.state ?? '');
    const rows = printerRows(queue, items, status, busy, now);
    laneOrder.set(queue.id, rows);
    const entries = groupRuns(rows, samePrinterBatch, groupBatches);
    sections.push({ lane: queue.id, queue, finished, active, failed: queueFailed, entries, rows });
    printerEntries.push(...entries);
  }
  // Always there, empty too: it is where work is added to the AutoQueue.
  // The AutoQueue is the last section, as its work is the last part of the list.
  sections.push(...emptySections, { lane: 'auto', queue: undefined, finished: [], active: [], failed: [], entries: autoEntries, rows: autoRows });
  const active = sections.flatMap((section) => section.active).sort((a, b) =>
    (a.endMs ?? Number.POSITIVE_INFINITY) - (b.endMs ?? Number.POSITIVE_INFINITY)
    || a.queue.printer_name?.localeCompare(b.queue.printer_name ?? '', undefined, { numeric: true }) || 0);

  const head = (entry: Entry) => entryRows(entry)[0] as PrinterRow;
  const waits = (row: PrinterRow) => row.held || row.blocked != null;
  printerEntries.sort((a, b) => {
    const x = head(a);
    const y = head(b);
    if (waits(x) !== waits(y)) return waits(x) ? 1 : -1;
    const sx = x.startMs ?? Number.POSITIVE_INFINITY;
    const sy = y.startMs ?? Number.POSITIVE_INFINITY;
    if (sx !== sy) return sx - sy;
    return (x.queue?.printer_name ?? '').localeCompare(y.queue?.printer_name ?? '', undefined, { numeric: true })
      || x.item.position - y.item.position;
  });

  const rowByKey = new Map<string, Row>();
  for (const rows of laneOrder.values()) for (const row of rows) rowByKey.set(row.key, row);

  // The list: every printer's skipped first, then cancelled, then failed; by printer within each.
  const failedEntries = sections.flatMap((section) => section.failed)
    .sort((a, b) => issueRank(entryStatus(a)) - issueRank(entryStatus(b)));
  const finished = sections.flatMap((section) => section.finished);
  return {
    sections, finished, active, failed: failedEntries, list: [...printerEntries, ...autoEntries],
    printerList: printerEntries, autoList: autoEntries, rowByKey, laneOrder,
  };
}

/**
 * The lane's new order after a drag: the moved rows land before the target when moving up and
 * after it when moving down. Null when the drop is not inside one lane.
 */
export function reorderLane(
  laneRows: Row[],
  moved: Row[],
  target: Row[],
): { id: number; position: number }[] | null {
  if (moved.length === 0 || target.length === 0) return null;
  const movedIds = new Set(moved.map((row) => row.item.id));
  const targetIds = new Set(target.map((row) => row.item.id));
  if ([...targetIds].some((id) => movedIds.has(id))) return null;
  const ids = laneRows.map((row) => row.item.id);
  const from = ids.findIndex((id) => movedIds.has(id));
  const to = ids.findIndex((id) => targetIds.has(id));
  if (from < 0 || to < 0) return null;
  const rest = laneRows.filter((row) => !movedIds.has(row.item.id));
  const targetFirst = rest.findIndex((row) => targetIds.has(row.item.id));
  let targetLast = targetFirst;
  while (targetLast + 1 < rest.length && targetIds.has(rest[targetLast + 1].item.id)) targetLast += 1;
  const insertAt = from < to ? targetLast + 1 : targetFirst;
  const movedInOrder = laneRows.filter((row) => movedIds.has(row.item.id));
  const next = [...rest.slice(0, insertAt), ...movedInOrder, ...rest.slice(insertAt)];
  return next.map((row, index) => ({ id: row.item.id, position: index + 1 }));
}

/** Σ of the copies' slicer estimates; null when any copy has none. */
export function totalSeconds(rows: Row[]): number | null {
  let sum = 0;
  for (const row of rows) {
    const seconds = row.item.print_time_seconds;
    if (!seconds || seconds <= 0) return null;
    sum += seconds;
  }
  return sum;
}

/** Until the printer is free: the running print's remaining time plus its queue's estimates; null when any is unknown. */
export function freeInSeconds(section: Section, now: number): number | null {
  let sum = 0;
  for (const row of section.active) {
    if (row.endMs == null) return null;
    sum += Math.max(0, (row.endMs - now) / 1000);
  }
  const queued = section.rows.length ? totalSeconds(section.rows) : 0;
  return queued == null ? null : sum + queued;
}

/** Σ of the copies' filament grams; null when no copy knows its weight. AutoQueue rows carry none. */
export function totalGrams(rows: Row[]): number | null {
  let sum = 0;
  let known = false;
  for (const row of rows) {
    if (row.kind !== 'printer') continue;
    const grams = row.item.filament_used_grams;
    if (grams != null && grams > 0) {
      sum += grams;
      known = true;
    }
  }
  return known ? sum : null;
}
