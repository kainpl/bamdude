import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../api/client';
import type { AutoQueueItem, PrintQueueItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { invalidateOrderViews, invalidateQueueViews } from '../../utils/queryInvalidation';

type Act<V> = { mutate: (variables: V) => void };
type Order = { id: number; position: number }[];

/** The page's commands, one shape for the real farm and for the demo. */
export interface QueueActions {
  start: Act<number>;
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
  autoCancel: Act<number>;
  autoAssign: Act<AutoQueueItem>;
  autoRebalance: Act<number[]>;
  reorderAuto: Act<Order>;
  /** The demo's own «to AutoQueue»; the real page uses `MoveToAutoButton`. */
  moveToAuto?: Act<PrintQueueItem>;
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

  const busy = [start, cancel, move, bump, bumpBottom, clone, skip, toggleManualStart, retry, unskip, remove, cancelBatch, cloneBatch,
    ungroup, group, reorderPrinter, pausePrint, resumePrint, stopPrint, autoCancel, autoAssign, autoRebalance, reorderAuto].some((m) => m.isPending);

  return {
    start, cancel, move, bump, bumpBottom, clone, skip, toggleManualStart, retry, unskip, remove, cancelBatch, cloneBatch, ungroup, group,
    reorderPrinter, pausePrint, resumePrint, stopPrint, autoCancel, autoAssign, autoRebalance, reorderAuto, busy,
  };
}
