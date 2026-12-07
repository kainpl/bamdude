import { describe, expect, it } from 'vitest';
import type { AutoQueueItem, PrinterQueue, PrinterStatus, PrintQueueItem } from '../../api/client';
import { buildQueueModel, entryRows, reorderLane } from '../../components/QueueNew/model';

const NOW = Date.parse('2026-12-06T12:00:00Z');

function queue(id: number, name: string, extra: Partial<PrinterQueue> = {}): PrinterQueue {
  return {
    id, printer_id: id, printer_name: name, status: 'idle', is_paused: false, auto_distribute_eligible: true,
    last_activity_at: null, current_item_id: null, pending_count: 0, completed_count: 0, failed_count: 0,
    cancelled_count: 0, skipped_count: 0, total_count: 0, created_at: '', updated_at: '', ...extra,
  };
}

function item(id: number, queueId: number, position: number, extra: Partial<PrintQueueItem> = {}): PrintQueueItem {
  return {
    id, queue_id: queueId, printer_id: queueId, position, status: 'pending', waiting_reason: null,
    archive_id: null, library_file_id: id, origin: 'queue', scheduled_time: null, manual_start: false,
    print_time_seconds: 3600, batch_id: null, created_at: '', library_file_name: `f${id}.3mf`,
    ...extra,
  } as PrintQueueItem;
}

function auto(id: number, position: number, extra: Partial<AutoQueueItem> = {}): AutoQueueItem {
  return { id, position, status: 'pending', batch_id: null, waiting_reason: null, been_jumped: false, created_at: '', ...extra } as AutoQueueItem;
}

const online = (extra: Partial<PrinterStatus> = {}) => ({ connected: true, state: 'IDLE', remaining_time: null, ...extra }) as PrinterStatus;

function build(args: Partial<Parameters<typeof buildQueueModel>[0]>) {
  return buildQueueModel({
    queues: [], pending: [], printing: [], autoItems: [], statuses: new Map(), shortestFirst: false, now: NOW, ...args,
  });
}

describe('new queue page model', () => {
  it('chains expected times from the running print and orders the list by start', () => {
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      pending: [item(11, 1, 1), item(12, 1, 2), item(21, 2, 1, { print_time_seconds: 600 })],
      printing: [item(10, 1, 0, { status: 'printing' })],
      statuses: new Map([[1, online({ state: 'RUNNING', remaining_time: 30 })], [2, online()]]),
    });
    const rows = model.list.flatMap(entryRows);
    expect(rows.map((row) => row.item.id)).toEqual([21, 11, 12]);
    const a1 = model.rowByKey.get('q11');
    expect(a1?.kind === 'printer' && a1.startMs).toBe(NOW + 30 * 60_000);
    const a2 = model.rowByKey.get('q12');
    expect(a2?.kind === 'printer' && a2.endMs).toBe(NOW + 30 * 60_000 + 2 * 3600_000);
  });

  it('puts a running print above its printer queue, in its section and in the list', () => {
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      pending: [item(11, 1, 1)],
      printing: [item(10, 1, 0, { status: 'printing' }), item(20, 2, 0, { status: 'printing' })],
      statuses: new Map([[1, online({ state: 'RUNNING', remaining_time: 90 })], [2, online({ state: 'RUNNING', remaining_time: 15 })]]),
    });
    // B has nothing queued, but its running print still gives it a section.
    expect(model.sections.map((section) => [section.lane, section.active.map((row) => row.item.id)]))
      .toEqual([[1, [10]], [2, [20]], ['auto', []]]);
    // The list's running prints: the one finishing first on top.
    expect(model.active.map((row) => row.item.id)).toEqual([20, 10]);
    expect(model.active[0].endMs).toBe(NOW + 15 * 60_000);
    // A running print is not a queued row: no selection, no reordering.
    expect([...model.rowByKey.keys()]).toEqual(['q11']);
  });

  it('keeps a section for an idle empty printer, after the working ones; the AutoQueue last', () => {
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      pending: [item(21, 2, 1)],
      statuses: new Map([[1, online()], [2, online()]]),
    });
    expect(model.sections.map((section) => section.lane)).toEqual([2, 1, 'auto']);
    expect(model.list.flatMap(entryRows).map((row) => row.key)).toEqual(['q21']);
  });

  it('puts held and blocked work after the timed work, and AutoQueue last', () => {
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      pending: [item(11, 1, 1, { manual_start: true }), item(12, 1, 2), item(21, 2, 1)],
      autoItems: [auto(31, 1)],
      statuses: new Map([[1, online()]]), // B has no status: offline
    });
    expect(model.list.flatMap(entryRows).map((row) => row.key)).toEqual(['q12', 'q11', 'q21', 'a31']);
    const offline = model.rowByKey.get('q21');
    expect(offline?.kind === 'printer' && offline.blocked).toBe('offline');
    expect(model.sections.map((section) => section.lane)).toEqual([1, 2, 'auto']);
  });

  it('groups consecutive copies of one batch and leaves a lone copy a row', () => {
    const model = build({
      queues: [queue(1, 'A')],
      pending: [item(11, 1, 1, { batch_id: 'b' }), item(12, 1, 2, { batch_id: 'b' }), item(13, 1, 3, { batch_id: 'c' })],
      autoItems: [auto(31, 1, { batch_id: 'x' }), auto(32, 2, { batch_id: 'x' }), auto(33, 3, { batch_id: 'x', status: 'failed' })],
      statuses: new Map([[1, online()]]),
    });
    const printer = model.sections.find((section) => section.lane === 1)!;
    expect(printer.entries.map((entry) => entry.kind)).toEqual(['group', 'printer']);
    const autoSection = model.sections.find((section) => section.lane === 'auto')!;
    expect(autoSection.entries.map((entry) => entryRows(entry).length)).toEqual([2, 1]);
  });

  it('shows a held plate as the finished print, first, and its queue waits for it', () => {
    const plate = (state: string) => online({ state, awaiting_plate_clear: true });
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B'), queue(3, 'C')],
      pending: [item(11, 1, 1)],
      // B holds its plate with nothing queued; C was power-cycled into IDLE and still holds it.
      statuses: new Map([[1, plate('FINISH')], [2, plate('FAILED')], [3, plate('IDLE')]]),
    });
    expect(model.finished.map((row) => [row.lane, row.failed])).toEqual([[1, false], [2, true], [3, false]]);
    expect(model.sections.map((section) => [section.lane, section.finished.length])).toEqual([[1, 1], [2, 1], [3, 1], ['auto', 0]]);
    const waiting = model.rowByKey.get('q11');
    expect(waiting?.kind === 'printer' && [waiting.blocked, waiting.startMs]).toEqual(['plate', null]);
    // Not queued work: nothing to select or reorder.
    expect([...model.rowByKey.keys()]).toEqual(['q11']);
  });

  it('no finished row while the printer runs, or once the plate is answered', () => {
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      statuses: new Map([[1, online({ state: 'RUNNING', awaiting_plate_clear: true })], [2, online({ state: 'FINISH' })]]),
    });
    expect(model.finished).toEqual([]);
  });

  it('without grouping, every copy is its own row that names its batch, and moves alone', () => {
    const model = build({
      queues: [queue(1, 'A')],
      pending: [item(11, 1, 1, { batch_id: 'b' }), item(12, 1, 2, { batch_id: 'b' }), item(13, 1, 3)],
      autoItems: [auto(31, 1, { batch_id: 'x' }), auto(32, 2, { batch_id: 'x' })],
      failed: [item(41, 1, 4, { status: 'failed', batch_id: 'f' }), item(42, 1, 5, { status: 'failed', batch_id: 'f' })],
      statuses: new Map([[1, online()]]),
      groupBatches: false,
    });
    const printer = model.sections.find((section) => section.lane === 1)!;
    expect(printer.entries.map((entry) => entry.kind)).toEqual(['printer', 'printer', 'printer']);
    expect(printer.rows.map((row) => row.copies)).toEqual([2, 2, undefined]);
    expect(printer.failed.map((entry) => entry.kind === 'failed' && entry.copies)).toEqual([2, 2]);
    expect(model.autoList.map((entry) => entry.kind === 'auto' && entry.copies)).toEqual([2, 2]);
    // A copy dragged below the solo job leaves its batch's other copy where it was.
    const [first, , solo] = printer.entries;
    expect(reorderLane(model.laneOrder.get(1)!, entryRows(first), entryRows(solo))?.map((e) => e.id)).toEqual([12, 13, 11]);
  });

  it('reorders a lane: down lands after the target, up before it, groups move whole', () => {
    const model = build({
      queues: [queue(1, 'A')],
      pending: [item(11, 1, 1), item(12, 1, 2, { batch_id: 'b' }), item(13, 1, 3, { batch_id: 'b' }), item(14, 1, 4)],
      statuses: new Map([[1, online()]]),
    });
    const lane = model.laneOrder.get(1)!;
    const [first, group, last] = model.sections[0].entries;
    expect(reorderLane(lane, entryRows(first), entryRows(group))?.map((e) => e.id)).toEqual([12, 13, 11, 14]);
    expect(reorderLane(lane, entryRows(last), entryRows(group))?.map((e) => e.id)).toEqual([11, 14, 12, 13]);
    expect(reorderLane(lane, entryRows(group), entryRows(last))).toEqual([
      { id: 11, position: 1 }, { id: 14, position: 2 }, { id: 12, position: 3 }, { id: 13, position: 4 },
    ]);
  });

  it('puts the skipped jobs below the queue first, then the cancelled, then the failed — a batch folded within its state', () => {
    const below = (id: number, position: number, status: PrintQueueItem['status'], batch: string | null = null) =>
      item(id, 1, position, { status, batch_id: batch });
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B')],
      pending: [item(10, 1, 1)],
      failed: [
        below(11, 2, 'failed'), below(12, 3, 'cancelled', 'b'), below(13, 4, 'skipped'),
        below(14, 5, 'cancelled', 'b'), below(15, 6, 'failed', 'b'),
        item(21, 2, 1, { status: 'failed' }), item(22, 2, 2, { status: 'skipped' }),
      ],
      statuses: new Map([[1, online()], [2, online()]]),
    });
    const shape = (lane: number) => model.sections.find((section) => section.lane === lane)!.failed
      .map((entry) => entry.kind === 'failedGroup' ? entry.rows.map((row) => row.item.id) : entry.item.id);
    // The cancelled copies of batch b fold; its failed copy is a state of its own.
    expect(shape(1)).toEqual([13, [12, 14], 11, 15]);
    expect(shape(2)).toEqual([22, 21]);
    // The list: every printer's skipped, then cancelled, then failed.
    expect(model.failed.map((entry) => entry.kind === 'failedGroup' ? entry.rows.map((row) => row.item.id) : entry.item.id))
      .toEqual([13, 22, [12, 14], 11, 15, 21]);
    // Without grouping, a copy counts its batch within its own state.
    const flat = build({
      queues: [queue(1, 'A')],
      failed: [below(31, 1, 'cancelled', 'c'), below(32, 2, 'cancelled', 'c'), below(33, 3, 'failed', 'c')],
      statuses: new Map([[1, online()]]),
      groupBatches: false,
    });
    expect(flat.sections[0].failed.map((entry) => entry.kind === 'failed' && entry.copies)).toEqual([2, 2, undefined]);
  });

  it('shows failed jobs in their printer section, a run of one batch folded, and gives the printer a section', () => {
    const failed = (id: number, queueId: number, position: number, batch: string | null = null) =>
      item(id, queueId, position, { status: 'failed', batch_id: batch, error_code: 'cloggedNozzle' });
    const model = build({
      queues: [queue(1, 'A'), queue(2, 'B'), queue(3, 'C')],
      failed: [
        failed(11, 1, 1),
        failed(21, 2, 1), failed(22, 2, 2),
        failed(31, 3, 1, 'b'), failed(32, 3, 2, 'b'), failed(33, 3, 3, 'b'),
      ],
      statuses: new Map([[1, online()], [2, online()], [3, online()]]),
    });
    // Failed jobs alone keep a printer among the working sections, before the AutoQueue.
    expect(model.sections.map((section) => section.lane)).toEqual([1, 2, 3, 'auto']);
    const shape = (lane: number) => model.sections.find((section) => section.lane === lane)!.failed
      .map((entry) => entry.kind === 'failedGroup' ? entry.rows.map((row) => row.item.id) : entry.item.id);
    expect(shape(1)).toEqual([11]);
    expect(shape(2)).toEqual([21, 22]);
    expect(shape(3)).toEqual([[31, 32, 33]]);
    expect(model.failed).toHaveLength(4);
    // They are not queued work: no row of the lane, nothing in the list's queue.
    expect(model.rowByKey.size).toBe(0);
    expect(model.list).toEqual([]);
    expect(model.printerList).toEqual([]);
    expect(model.autoList).toEqual([]);
  });
});
