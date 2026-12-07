import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import type { AutoQueueItem, PrinterQueue, PrintQueueItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { buildDemo, type DemoState } from './demoData';
import type { QueueToggle } from './demoMode';
import type { QueueActions } from './useQueueActions';

type Order = { id: number; position: number }[];

/** Renumber one queue's rows 1..N in their current order. */
function renumber(rows: PrintQueueItem[], queueId: number): PrintQueueItem[] {
  const own = rows.filter((row) => row.queue_id === queueId).sort((a, b) => a.position - b.position);
  const position = new Map(own.map((row, index) => [row.id, index + 1]));
  return rows.map((row) => position.has(row.id) ? { ...row, position: position.get(row.id)! } : row);
}

/**
 * The demo queue: made-up jobs over the real printers, and commands that change only this state.
 * Off, it reads nothing; on, it reads the archive once for names, pictures and figures.
 */
export function useDemoQueue(enabled: boolean, queues: PrinterQueue[] | undefined) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { data: archives, isFetched } = useQuery({
    queryKey: ['queue-demo-archives'],
    queryFn: () => api.getArchives({ page: 1, per_page: 80, hide_duplicates: true }),
    enabled,
    staleTime: Infinity,
  });
  const [state, setState] = useState<DemoState | null>(null);
  const [generation, setGeneration] = useState(0);
  const ready = enabled && !!queues && isFetched;
  useEffect(() => {
    if (!ready) return;
    setState(buildDemo(queues!, archives?.data ?? [], Date.now(), t));
    // A new farm or a «regenerate» rebuilds; a status poll does not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, generation, queues?.map((queue) => queue.id).join(','), archives]);

  const regenerate = useCallback(() => setGeneration((value) => value + 1), []);

  const actions = useMemo((): QueueActions => {
    const done = (key: string, opts?: Record<string, unknown>) => showToast(t(key, opts), 'success');
    // The toast goes after the state change, never inside it: an updater may run twice.
    const update = (fn: (draft: DemoState) => DemoState, key?: string) => {
      setState((prev) => (prev ? fn(prev) : prev));
      if (key) done(key);
    };
    const pendingOp = (fn: (rows: PrintQueueItem[], draft: DemoState) => PrintQueueItem[], key: string) =>
      update((draft) => ({ ...draft, pending: fn(draft.pending, draft) }), key);
    const queueOf = (rows: PrintQueueItem[], id: number) => rows.find((row) => row.id === id)?.queue_id;
    // A skipped or cancelled job leaves the queue but stays below it, as the farm keeps it.
    const park = (picked: (row: PrintQueueItem) => boolean, status: 'skipped' | 'cancelled', key: string) => update((draft) => ({
      ...draft,
      pending: draft.pending.filter((row) => !picked(row)),
      failed: [...draft.failed, ...draft.pending.filter(picked).map((row) => ({
        ...row, status, completed_at: status === 'cancelled' ? new Date().toISOString() : null,
      } as PrintQueueItem))],
    }), key);
    const act = <V,>(run: (variables: V) => void) => ({ mutate: run });
    const autoOp = (fn: (rows: AutoQueueItem[]) => AutoQueueItem[], key?: string) =>
      update((draft) => ({ ...draft, auto: fn(draft.auto) }), key);
    const withStatus = (printerId: number, patch: Record<string, unknown>) => (draft: DemoState): DemoState => ({
      ...draft,
      statuses: { ...draft.statuses, [printerId]: { ...draft.statuses[printerId], ...patch } },
    });

    return {
      busy: false,
      start: act((id: number) => pendingOp((rows) => rows.map((row) => row.id === id ? { ...row, manual_start: false } : row), 'queueCard.toast.itemStarted')),
      cancel: act((id: number) => park((row) => row.id === id, 'cancelled', 'queue.toast.cancelled')),
      skip: act((id: number) => park((row) => row.id === id, 'skipped', 'queueCard.toast.skipped')),
      toggleManualStart: act((id: number) => pendingOp((rows) => rows.map((row) => row.id === id ? { ...row, manual_start: !row.manual_start } : row), 'queueCard.toast.manualStartToggled')),
      move: act(({ id, direction }: { id: number; direction: 'up' | 'down' }) => pendingOp((rows) => {
        const queueId = queueOf(rows, id);
        const own = rows.filter((row) => row.queue_id === queueId).sort((a, b) => a.position - b.position);
        const index = own.findIndex((row) => row.id === id);
        const other = own[direction === 'up' ? index - 1 : index + 1];
        if (!other) return rows;
        const mine = own[index].position;
        return rows.map((row) => row.id === id ? { ...row, position: other.position } : row.id === other.id ? { ...row, position: mine } : row);
      }, 'queueCard.toast.moved')),
      bump: act((id: number) => pendingOp((rows) => renumber(rows.map((row) => row.id === id ? { ...row, position: -1 } : row), queueOf(rows, id)!), 'queueCard.toast.bumped')),
      bumpBottom: act((id: number) => pendingOp((rows) => renumber(rows.map((row) => row.id === id ? { ...row, position: 1e9 } : row), queueOf(rows, id)!), 'queueCard.toast.bumpedBottom')),
      clone: act(({ id }: { id: number; keepOrder: boolean }) => update((draft) => {
        const source = draft.pending.find((row) => row.id === id);
        if (!source) return draft;
        const copy = { ...source, id: draft.nextId, position: source.position + 0.5 };
        return { ...draft, nextId: draft.nextId + 1, pending: renumber([...draft.pending, copy], source.queue_id) };
      }, 'queueCard.toast.cloned')),
      retry: act((id: number) => update((draft) => {
        const row = draft.failed.find((item) => item.id === id);
        if (!row) return draft;
        // Back to the end of its own queue, as a job that waits again.
        const end = Math.max(0, ...draft.pending.filter((item) => item.queue_id === row.queue_id).map((item) => item.position));
        const again = { ...row, status: 'pending', error_code: null, error_message: null, completed_at: null, position: end + 1 } as PrintQueueItem;
        return { ...draft, failed: draft.failed.filter((item) => item.id !== id), pending: [...draft.pending, again] };
      }, 'queueCard.toast.retrying')),
      unskip: act((id: number) => update((draft) => {
        const row = draft.failed.find((item) => item.id === id);
        if (!row) return draft;
        const end = Math.max(0, ...draft.pending.filter((item) => item.queue_id === row.queue_id).map((item) => item.position));
        const again = { ...row, status: 'pending', position: end + 1 } as PrintQueueItem;
        return { ...draft, failed: draft.failed.filter((item) => item.id !== id), pending: [...draft.pending, again] };
      }, 'queueCard.toast.unskipped')),
      remove: act((id: number) => update((draft) => ({ ...draft, failed: draft.failed.filter((item) => item.id !== id) }), 'queueCard.toast.removed')),
      cancelBatch: act(({ batchId, queueId }: { batchId: string; queueId: number }) =>
        park((row) => row.batch_id === batchId && row.queue_id === queueId, 'cancelled', 'queueCard.toast.batchCancelled')),
      cloneBatch: act(({ batchId, queueId }: { batchId: string; queueId: number; keepOrder: boolean }) => update((draft) => {
        const copies = draft.pending.filter((row) => row.batch_id === batchId && row.queue_id === queueId);
        const end = Math.max(0, ...draft.pending.filter((row) => row.queue_id === queueId).map((row) => row.position));
        const newBatch = `${batchId}-copy-${draft.nextId}`;
        return {
          ...draft,
          nextId: draft.nextId + copies.length,
          pending: [...draft.pending, ...copies.map((row, index) => ({ ...row, id: draft.nextId + index, position: end + index + 1, batch_id: newBatch }))],
        };
      }, 'queueCard.toast.batchCloned')),
      ungroup: act(({ batchId, queueId }: { batchId: string; queueId: number }) =>
        pendingOp((rows) => rows.map((row) => row.batch_id === batchId && row.queue_id === queueId ? { ...row, batch_id: null } : row), 'queueCard.batch.ungrouped')),
      group: act((ids: number[]) => update((draft) => {
        const batchId = `demo-batch-group-${draft.nextId}`;
        return { ...draft, nextId: draft.nextId + 1, pending: draft.pending.map((row) => ids.includes(row.id) ? { ...row, batch_id: batchId } : row) };
      }, 'queueCard.batch.grouped')),
      reorderPrinter: act((order: Order) => update((draft) => {
        const position = new Map(order.map((entry) => [entry.id, entry.position]));
        return { ...draft, pending: draft.pending.map((row) => position.has(row.id) ? { ...row, position: position.get(row.id)! } : row) };
      })),
      pausePrint: act((printerId: number) => update((draft) => {
        return withStatus(printerId, { state: 'PAUSE' })(draft);
      }, 'queueCard.toast.paused')),
      resumePrint: act((printerId: number) => update((draft) => {
        return withStatus(printerId, { state: 'RUNNING' })(draft);
      }, 'queueCard.toast.resumed')),
      stopPrint: act((printerId: number) => update((draft) => {
        const next = withStatus(printerId, { state: 'IDLE', progress: 0, remaining_time: null })(draft);
        return { ...next, printing: next.printing.filter((row) => row.printer_id !== printerId) };
      }, 'queueCard.toast.stopped')),
      autoCancel: act((id: number) => autoOp((rows) => rows.filter((row) => row.id !== id), 'autoQueue.cancelled')),
      autoAssign: act((item: AutoQueueItem) => update((draft) => {
        if (item.status === 'failed') {
          return { ...draft, auto: draft.auto.map((row) => row.id === item.id ? { ...row, status: 'pending', waiting_reason: null, source_storage: 'ready' } : row) };
        }
        // To a printer of its model (any printer for «any model»), at the end of its queue.
        const queue = (queues ?? []).find((candidate) => !item.target_model || candidate.printer_model === item.target_model) ?? queues?.[0];
        if (!queue) return draft;
        const end = Math.max(0, ...draft.pending.filter((row) => row.queue_id === queue.id).map((row) => row.position));
        const template = draft.pending[0];
        const job = {
          ...(template ?? {}),
          id: draft.nextId,
          queue_id: queue.id,
          printer_id: queue.printer_id,
          printer_name: queue.printer_name,
          position: end + 1,
          status: 'pending',
          batch_id: null,
          manual_start: false,
          waiting_reason: null,
          scheduled_time: null,
          archive_id: item.archive_id,
          archive_name: item.archive_name,
          archive_thumbnail: item.archive_thumbnail,
          library_file_id: null,
          print_time_seconds: item.print_time_seconds,
          plate_id: item.plate_id,
          sliced_for_model: queue.printer_model,
          auto_eject: item.auto_eject,
        } as PrintQueueItem;
        return { ...draft, nextId: draft.nextId + 1, pending: [...draft.pending, job], auto: draft.auto.filter((row) => row.id !== item.id) };
      }, item.status === 'failed' ? 'autoQueue.retryQueued' : 'autoQueue.assigned')),
      autoRebalance: act(() => showToast(t('queueNew.demo.blocked'), 'info')),
      reorderAuto: act((order: Order) => autoOp((rows) => {
        const position = new Map(order.map((entry) => [entry.id, entry.position]));
        return rows.map((row) => position.has(row.id) ? { ...row, position: position.get(row.id)! } : row);
      })),
      moveToAuto: act((item: PrintQueueItem) => update((draft) => {
        const end = Math.max(0, ...draft.auto.map((row) => row.position));
        const template = draft.auto[0];
        const job = {
          ...(template ?? {}),
          id: draft.nextId,
          position: end + 1,
          status: 'pending',
          batch_id: null,
          waiting_reason: null,
          failed_return_count: 0,
          rebalanced_from_model: null,
          project_line_id: null,
          forced_filament_colors: {},
          force_color_match: false,
          target_model: item.sliced_for_model ?? null,
          archive_id: item.archive_id,
          archive_name: item.archive_name,
          archive_thumbnail: item.archive_thumbnail,
          library_file_id: null,
          print_time_seconds: item.print_time_seconds ?? null,
          plate_id: item.plate_id,
          required_filament_types: item.filament_type ? [item.filament_type] : null,
          source_storage: 'ready',
        } as AutoQueueItem;
        return { ...draft, nextId: draft.nextId + 1, pending: draft.pending.filter((row) => row.id !== item.id), auto: [...draft.auto, job] };
      }, 'queueNew.demo.movedToAuto')),
    };
  }, [queues, showToast, t]);

  // The header's pause and resume, on the demo's copy: Resume releases a halt of either kind, as the farm's does.
  const toggleQueue = useCallback((queueId: number, data: QueueToggle) => {
    setState((prev) => {
      if (!prev) return prev;
      const halt = { ...prev.halts[queueId] };
      if (data.status === 'idle') delete halt.status;
      if (data.status === 'paused') halt.status = 'paused';
      if (data.is_paused !== undefined) halt.is_paused = data.is_paused;
      return { ...prev, halts: { ...prev.halts, [queueId]: halt } };
    });
    showToast(t('queueCard.toast.statusUpdated'), 'success');
  }, [showToast, t]);

  return { state, actions, regenerate, toggleQueue };
}
