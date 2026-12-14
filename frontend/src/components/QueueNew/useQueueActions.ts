import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../api/client';
import type { AutoQueueItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { invalidateOrderViews, invalidateQueueViews } from '../../utils/queryInvalidation';

type Act<V> = { mutate: (variables: V) => void };
type Order = { id: number; position: number }[];
/** One selected job to copy: its own queue's Clone, with or without its order. */
export type CloneEntry = { kind: 'printer' | 'auto'; id: number; keepOrder: boolean };
/** The selection's Label: one text for every selected job, or `null` to clear it. */
export type LabelChange = { printerIds: number[]; autoIds: number[]; label: string | null };

/** The page's commands. */
export interface QueueActions {
  start: Act<number>;
  /** «Print anyway» past a short spool «Loaded filament first» holds the job for (G02 N12). */
  printAnyway: Act<number>;
  cancel: Act<number>;
  move: Act<{ id: number; direction: 'up' | 'down' }>;
  bump: Act<number>;
  bumpBottom: Act<number>;
  clone: Act<{ id: number; keepOrder: boolean }>;
  skip: Act<number>;
  toggleManualStart: Act<number>;
  /** A failed or cancelled job: back to the queue, or out of it. */
  retry: Act<number>;
  /** A skipped job: back to the queue. */
  unskip: Act<number>;
  remove: Act<number>;
  cancelBatch: Act<{ batchId: string; queueId: number }>;
  cloneBatch: Act<{ batchId: string; queueId: number; keepOrder: boolean }>;
  ungroup: Act<{ batchId: string; queueId: number }>;
  group: Act<number[]>;
  reorderPrinter: Act<Order>;
  pausePrint: Act<number>;
  resumePrint: Act<number>;
  stopPrint: Act<number>;
  /** The selection's Clone: each job copied into its own queue, one toast for all. */
  cloneSelected: Act<CloneEntry[]>;
  /** The selection's Label; `onSuccess` runs once every request has answered. */
  labelSelected: { mutate: (variables: LabelChange, options?: { onSuccess?: () => void }) => void };
  autoCancel: Act<number>;
  autoClone: Act<{ id: number; keepOrder: boolean }>;
  autoAssign: Act<AutoQueueItem>;
  autoRebalance: Act<number[]>;
  reorderAuto: Act<Order>;
  busy: boolean;
}

/**
 * Every command of the new queue page: the same API calls, toasts and invalidations as the
 * printer queue card and the AutoQueue panel, gathered in one place for the rows.
 */
export function useQueueActions(): QueueActions {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const refreshQueues = () => invalidateQueueViews(queryClient);
  const refreshAuto = () => queryClient.invalidateQueries({ queryKey: ['auto-queue'] });
  const fail = (err: Error) => showToast(err.message, 'error');
  const done = (key: string) => () => {
    refreshQueues();
    showToast(t(key), 'success');
  };

  const start = useMutation({ mutationFn: (id: number) => api.startQueueItem(id), onSuccess: done('queueCard.toast.itemStarted'), onError: fail });
  const printAnyway = useMutation({
    mutationFn: (id: number) => api.printQueueItemAnyway(id),
    onSuccess: done('queueCard.toast.printingAnyway'),
    onError: (err: Error) => {
      refreshQueues();
      fail(err);
    },
  });
  const cancel = useMutation({ mutationFn: (id: number) => api.cancelQueueItem(id), onSuccess: done('queue.toast.cancelled'), onError: fail });
  const move = useMutation({
    mutationFn: ({ id, direction }: { id: number; direction: 'up' | 'down' }) => api.reorderQueueItem(id, direction),
    onSuccess: done('queueCard.toast.moved'),
    onError: fail,
  });
  const bump = useMutation({ mutationFn: (id: number) => api.bumpQueueItem(id), onSuccess: done('queueCard.toast.bumped'), onError: fail });
  const bumpBottom = useMutation({ mutationFn: (id: number) => api.bumpQueueItemBottom(id), onSuccess: done('queueCard.toast.bumpedBottom'), onError: fail });
  const clone = useMutation({
    mutationFn: ({ id, keepOrder }: { id: number; keepOrder: boolean }) => api.cloneQueueItem(id, 'single', keepOrder),
    onSuccess: done('queueCard.toast.cloned'),
    onError: fail,
  });
  const skip = useMutation({
    mutationFn: (id: number) => api.skipQueueItem(id),
    onSuccess: done('queueCard.toast.skipped'),
    onError: (err: Error) => {
      // The skip's compare-and-set lost (409): the row stopped being pending and nothing was skipped.
      if (err instanceof ApiError && err.status === 409) {
        refreshQueues();
        showToast(t('queueCard.toast.skipChanged'), 'error');
        return;
      }
      fail(err);
    },
  });
  const toggleManualStart = useMutation({
    mutationFn: (id: number) => api.toggleManualStart(id),
    onSuccess: done('queueCard.toast.manualStartToggled'),
    onError: fail,
  });
  const retry = useMutation({ mutationFn: (id: number) => api.retryQueueItem(id), onSuccess: done('queueCard.toast.retrying'), onError: fail });
  const unskip = useMutation({ mutationFn: (id: number) => api.unskipQueueItem(id), onSuccess: done('queueCard.toast.unskipped'), onError: fail });
  const remove = useMutation({ mutationFn: (id: number) => api.removeFromQueue(id), onSuccess: done('queueCard.toast.removed'), onError: fail });
  // A batch action names the queue in front of the operator: one batch's copies can sit on several printers.
  const cancelBatch = useMutation({
    mutationFn: ({ batchId, queueId }: { batchId: string; queueId: number }) => api.cancelBatch(batchId, queueId),
    onSuccess: done('queueCard.toast.batchCancelled'),
    onError: fail,
  });
  const cloneBatch = useMutation({
    mutationFn: ({ batchId, queueId, keepOrder }: { batchId: string; queueId: number; keepOrder: boolean }) =>
      api.cloneBatch(batchId, queueId, 'batch', keepOrder),
    onSuccess: done('queueCard.toast.batchCloned'),
    onError: fail,
  });
  const ungroup = useMutation({
    mutationFn: ({ batchId, queueId }: { batchId: string; queueId: number }) => api.ungroupBatch(batchId, queueId),
    onSuccess: done('queueCard.batch.ungrouped'),
    onError: fail,
  });
  const group = useMutation({
    mutationFn: (ids: number[]) => api.groupItemsIntoBatch(ids),
    onSuccess: done('queueCard.batch.grouped'),
    onError: fail,
  });
  // One request per job, in order: a copy goes last in its queue, so the copies keep the selection's order.
  const cloneSelected = useMutation({
    mutationFn: async (entries: CloneEntry[]) => {
      let cloned = 0;
      let reason: string | null = null;
      for (const entry of entries) {
        try {
          if (entry.kind === 'printer') await api.cloneQueueItem(entry.id, 'single', entry.keepOrder);
          else await api.cloneAutoQueueItem(entry.id, entry.keepOrder);
          cloned += 1;
        } catch (err) {
          reason ??= err instanceof Error ? err.message : String(err);
        }
      }
      return { cloned, total: entries.length, reason };
    },
    onSuccess: ({ cloned, total, reason }) => {
      refreshQueues();
      refreshAuto();
      if (reason == null) showToast(t('queueNew.selection.cloned', { count: cloned }), 'success');
      else showToast(t('queueNew.selection.clonedSome', { cloned, total, reason }), 'error');
    },
    onError: fail,
  });
  // The printer rows in one bulk edit (only waiting ones change), the AutoQueue's one by one.
  const labelSelected = useMutation({
    mutationFn: async ({ printerIds, autoIds, label }: LabelChange) => {
      let labelled = 0;
      let reason: string | null = null;
      if (printerIds.length > 0) {
        try {
          labelled += (await api.bulkUpdateQueue({ item_ids: printerIds, label })).updated_count;
        } catch (err) {
          reason = err instanceof Error ? err.message : String(err);
        }
      }
      for (const id of autoIds) {
        try {
          await api.updateAutoQueueItem(id, { label });
          labelled += 1;
        } catch (err) {
          reason ??= err instanceof Error ? err.message : String(err);
        }
      }
      return { labelled, total: printerIds.length + autoIds.length, reason };
    },
    onSuccess: ({ labelled, total, reason }) => {
      refreshQueues();
      refreshAuto();
      if (labelled === total) showToast(t('queueNew.selection.labelled', { count: labelled }), 'success');
      else showToast(t('queueNew.selection.labelledSome', { labelled, total, reason: reason ?? t('queueNew.selection.labelWaitingOnly') }), 'error');
    },
    onError: fail,
  });
  const reorderPrinter = useMutation({
    mutationFn: (entries: { id: number; position: number }[]) => api.reorderQueue(entries),
    onSuccess: refreshQueues,
    onError: fail,
  });

  // The printer's running print: the old card's three controls, by printer.
  const refreshStatus = (printerId: number) => queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
  const pausePrint = useMutation({
    mutationFn: (printerId: number) => api.pausePrint(printerId),
    onSuccess: (_, printerId) => {
      refreshStatus(printerId);
      showToast(t('queueCard.toast.paused'), 'success');
    },
    onError: fail,
  });
  const resumePrint = useMutation({
    mutationFn: (printerId: number) => api.resumePrint(printerId),
    onSuccess: (_, printerId) => {
      refreshStatus(printerId);
      showToast(t('queueCard.toast.resumed'), 'success');
    },
    onError: fail,
  });
  const stopPrint = useMutation({
    mutationFn: (printerId: number) => api.stopPrint(printerId),
    onSuccess: (_, printerId) => {
      refreshStatus(printerId);
      refreshQueues();
      showToast(t('queueCard.toast.stopped'), 'success');
    },
    onError: fail,
  });

  const autoCancel = useMutation({
    mutationFn: (id: number) => api.removeFromAutoQueue(id),
    onSuccess: () => {
      refreshAuto();
      showToast(t('autoQueue.cancelled'));
    },
    onError: fail,
  });
  const autoClone = useMutation({
    mutationFn: ({ id, keepOrder }: { id: number; keepOrder: boolean }) => api.cloneAutoQueueItem(id, keepOrder),
    onSuccess: () => {
      refreshAuto();
      showToast(t('queueCard.toast.cloned'), 'success');
    },
    onError: fail,
  });
  const autoAssign = useMutation({
    mutationFn: (item: AutoQueueItem) => item.status === 'failed' ? api.retryAutoQueue(item.id) : api.assignAutoQueueNow(item.id),
    onSuccess: (item) => {
      refreshAuto();
      refreshQueues();
      showToast(t(item.status === 'pending' ? 'autoQueue.retryQueued' : 'autoQueue.assigned'));
    },
    onError: (err: Error) => {
      refreshAuto();
      fail(err);
    },
  });
  const autoRebalance = useMutation({
    mutationFn: (ids: number[]) => api.rebalanceAutoQueueItems(ids),
    onSuccess: (result) => {
      refreshAuto();
      refreshQueues();
      invalidateOrderViews(queryClient);
      if (result.converted > 0) {
        showToast(t('autoQueue.rebalance.moved', {
          parts: result.moved_parts,
          converted: result.converted,
          created: result.created,
        }), 'success');
      } else if (result.skipped.length > 0) {
        showToast(t(`autoQueue.rebalance.skipped.${result.skipped[0].reason}`), 'info');
      } else {
        showToast(t('autoQueue.rebalance.nothing'), 'info');
      }
    },
    // A long run goes in chunks; an earlier chunk's moves are durable, so the views are re-read on error too.
    onError: (err: Error) => {
      refreshAuto();
      refreshQueues();
      invalidateOrderViews(queryClient);
      fail(err);
    },
  });
  const reorderAuto = useMutation({
    mutationFn: (entries: { id: number; position: number }[]) => api.reorderAutoQueue(entries),
    onSuccess: refreshAuto,
    onError: fail,
  });

  const busy = [start, printAnyway, cancel, move, bump, bumpBottom, clone, skip, toggleManualStart, retry, unskip, remove, cancelBatch, cloneBatch,
    ungroup, group, cloneSelected, labelSelected, reorderPrinter, pausePrint, resumePrint, stopPrint, autoCancel, autoClone, autoAssign, autoRebalance,
    reorderAuto].some((m) => m.isPending);

  return {
    start, printAnyway, cancel, move, bump, bumpBottom, clone, skip, toggleManualStart, retry, unskip, remove, cancelBatch, cloneBatch, ungroup, group,
    cloneSelected, labelSelected, reorderPrinter, pausePrint, resumePrint, stopPrint, autoCancel, autoClone, autoAssign, autoRebalance, reorderAuto, busy,
  };
}
