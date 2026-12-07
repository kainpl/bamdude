import { useEffect, useRef, useState } from 'react';
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { RotateCcw, Trash2 } from 'lucide-react';
import { api, ApiError, type PrinterQueue, type PrintQueueItem } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { invalidateQueueViews } from '../../utils/queryInvalidation';
import { isStaleClaim } from '../../utils/failureText';
import { ConfirmModal } from '../ConfirmModal';
import { useDemoMode } from './demoMode';
import { entryStatus, type FailedEntry } from './model';
import type { QueueActions } from './useQueueActions';

type RetrySelection = {
  ids: number[];
  failed: number;
  cancelled: number[];
  /** Rows a plate gate waits on: never sent, but named in the confirmation and the result (spec A4). */
  held: number;
};
type DeleteSelection = { ids: number[]; failed: number; cancelled: number };

const rowsOf = (entries: FailedEntry[]) => entries.flatMap((entry) => entry.kind === 'failedGroup' ? entry.rows : [entry]);

/**
 * A printer's «Retry all» and «Remove all» for the jobs below its queue — the old card's Problems block, kept as
 * a pair of commands above those rows. Each reads the queue's rows afresh at the click, every page of them, and
 * freezes them for its confirmation: the list refetches behind an open dialog, and a row that failed after the
 * operator looked must not ride along unseen. Retry never sends a row its plate answer waits on (named instead),
 * one whose execution claim went stale or one returned to the AutoQueue; Remove takes failed and cancelled rows
 * the viewer may delete — never a skipped one, which goes back to the queue rather than out of it.
 */
export function QueueIssueActions({ queue, entries, actions }: { queue: PrinterQueue; entries: FailedEntry[]; actions: QueueActions }) {
  const { t } = useTranslation();
  const { hasPermission, canModify } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const demo = useDemoMode();
  const queueId = queue.id;
  const printerName = queue.printer_name ?? String(queue.printer_id);
  const [loading, setLoading] = useState<'delete' | 'retry' | null>(null);
  const [confirmRetry, setConfirmRetry] = useState<RetrySelection | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<DeleteSelection | null>(null);
  const loadRef = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const retryInFlight = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; loadRef.current?.abort(); };
  }, []);

  const shown = entries.filter((entry) => entryStatus(entry) !== 'skipped');
  const canUpdate = hasPermission('queue:update_all');
  const canDelete = hasPermission('queue:delete_all') || hasPermission('queue:delete_own');

  // The callbacks own the request and its result even if a virtualized section unmounts.
  const retryRequests = useIsMutating({ mutationKey: ['queue-bulk-retry', queueId] });
  const retryAll = useMutation({
    mutationKey: ['queue-bulk-retry', queueId],
    mutationFn: (selection: RetrySelection) => api.bulkRetryQueueItems(queueId, selection.ids, selection.cancelled),
    onSuccess: (result, selection) => {
      if (mounted.current) setConfirmRetry(null);
      const complete = result.retried.length === selection.ids.length;
      const summary = t(complete ? 'queueCard.issues.retryAllDone' : 'queueCard.issues.retryAllPartial',
        { count: result.retried.length, total: selection.ids.length });
      // What the server left in place, plus the rows held for their plate answer that were never sent.
      const left = new Map<string, number>();
      for (const row of result.left_in_place) left.set(row.reason, (left.get(row.reason) ?? 0) + 1);
      if (selection.held) left.set('plate_answer_required', (left.get('plate_answer_required') ?? 0) + selection.held);
      const reasons = [...left].map(([reason, count]) => t(`queueCard.issues.retryReasons.${reason}`, { count }));
      if (result.not_attempted.length) reasons.push(t('queueCard.issues.retryNotAttempted', { count: result.not_attempted.length }));
      showToast([summary, ...reasons].join(' '), complete && !selection.held ? 'success' : 'warning');
    },
    onError: (error: Error) => {
      if (mounted.current) setConfirmRetry(null);
      showToast(error instanceof ApiError && error.code === 'stale_execution_claim'
        ? t('printStateRecovery.staleClaim', { archive: error.archiveId ?? '—' })
        : t('queueCard.issues.retryAllUnknown'), 'warning');
    },
    onSettled: () => {
      retryInFlight.current = false;
      invalidateQueueViews(queryClient);
    },
  });
  const deleteAll = useMutation({
    mutationFn: (ids: number[]) => api.bulkDeleteQueueItems(ids),
    onSuccess: (res) => {
      setConfirmDelete(null);
      invalidateQueueViews(queryClient);
      if (res.deleted_count === 0) {
        showToast(t('queueCard.toast.issuesNoneRemoved'), 'info');
        return;
      }
      showToast(t('queueCard.toast.issuesDeleted', { count: res.deleted_count }), 'success');
      if (res.skipped_count > 0) showToast(t('queueCard.toast.issuesLeft', { count: res.skipped_count }), 'info');
    },
    onError: (err: Error) => {
      setConfirmDelete(null);
      showToast(err.message, 'error');
    },
  });
  const retryBusy = retryRequests > 0 || retryAll.isPending || confirmRetry !== null;

  // The rows as the farm has them now, every page of them (the demo: as the page has them).
  const freshRows = async (signal: AbortSignal): Promise<PrintQueueItem[]> => {
    if (demo) return rowsOf(entries).map((row) => row.item);
    const rows: PrintQueueItem[] = [];
    let cursor: number | undefined;
    do {
      const page = await api.getQueueIssues(queueId, { cursor, limit: 100, signal });
      rows.push(...page.items);
      cursor = page.next_cursor ?? undefined;
    } while (cursor !== undefined && !signal.aborted);
    return rows;
  };

  const start = async (action: 'delete' | 'retry') => {
    loadRef.current?.abort();
    const controller = new AbortController();
    loadRef.current = controller;
    setLoading(action);
    try {
      const rows = (await freshRows(controller.signal)).filter((item) => item.status === 'failed' || item.status === 'cancelled');
      if (controller.signal.aborted) return;
      if (action === 'retry') {
        const candidate = (item: PrintQueueItem) => !isStaleClaim(item.error_code) && item.returned_receipt_identity == null;
        const retryable = (item: PrintQueueItem) => candidate(item) && !item.plate_answer_required;
        const failed = rows.filter((item) => item.status === 'failed' && retryable(item));
        const cancelled = rows.filter((item) => item.status === 'cancelled' && retryable(item));
        const held = new Set(rows.filter((item) => candidate(item) && item.plate_answer_required).map((item) => item.id)).size;
        const ids = [...new Set([...failed, ...cancelled].map((item) => item.id))];
        if (!ids.length) showToast(held ? t('queueCard.issues.retryAllOnlyHeld', { count: held }) : t('queueCard.issues.retryAllNone'), 'info');
        else setConfirmRetry({ ids, failed: new Set(failed.map((item) => item.id)).size, cancelled: [...new Set(cancelled.map((item) => item.id))], held });
        return;
      }
      const mine = rows.filter((item) => canModify('queue', 'delete', item.created_by_id));
      const failed = mine.filter((item) => item.status === 'failed').length;
      if (mine.length === 0) {
        showToast(t('queueCard.toast.issuesNoneRemoved'), 'info');
        return;
      }
      setConfirmDelete({ ids: mine.map((item) => item.id), failed, cancelled: mine.length - failed });
    } catch (error) {
      if (!controller.signal.aborted) showToast((error as Error).message, 'error');
    } finally {
      if (loadRef.current === controller) {
        loadRef.current = null;
        setLoading(null);
      }
    }
  };
  // A click while loading stops the load instead of starting another.
  const press = (action: 'delete' | 'retry') => () => {
    if (loading === action) loadRef.current?.abort();
    else void start(action);
  };

  if (shown.length === 0 || (!canUpdate && !canDelete)) return null;
  const button = 'flex shrink-0 items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] disabled:opacity-50';
  return (
    <div className="flex flex-wrap items-center justify-end gap-1" data-testid={`queue-issue-actions-${queueId}`}>
      {canUpdate && (
        <button type="button" onClick={press('retry')} className={`${button} text-bambu-green hover:bg-bambu-green/20`}
          disabled={deleteAll.isPending || retryBusy || !!confirmDelete || (loading !== null && loading !== 'retry')}>
          <RotateCcw className="h-3 w-3" />
          {loading === 'retry' ? t('queueCard.issues.cancelLoading') : t('queueCard.issues.retryAllStart')}
        </button>
      )}
      {canDelete && (
        <button type="button" onClick={press('delete')} className={`${button} text-red-700 hover:bg-red-500/20 dark:text-red-400`}
          disabled={deleteAll.isPending || retryBusy || (loading !== null && loading !== 'delete')}>
          <Trash2 className="h-3 w-3" />
          {loading === 'delete' ? t('queueCard.issues.cancelLoading') : t('queueCard.issues.deleteAllStart')}
        </button>
      )}
      {confirmRetry && (
        <ConfirmModal
          title={t('queueCard.issues.retryAllTitle')}
          message={[t('queueCard.issues.retryAllMessage', {
            count: confirmRetry.ids.length, failed: confirmRetry.failed, cancelled: confirmRetry.cancelled.length, printer: printerName,
          }), ...(confirmRetry.held ? [t('queueCard.issues.retryReasons.plate_answer_required', { count: confirmRetry.held })] : [])].join('\n')}
          confirmText={t('queueCard.issues.retryAllConfirm')}
          isLoading={retryAll.isPending}
          loadingText={t('queueCard.issues.retryAllSending')}
          onConfirm={() => {
            if (demo) {
              confirmRetry.ids.forEach((id) => actions.retry.mutate(id));
              setConfirmRetry(null);
              return;
            }
            if (retryInFlight.current) return;
            retryInFlight.current = true;
            retryAll.mutate(confirmRetry);
          }}
          onCancel={() => setConfirmRetry(null)}
        />
      )}
      {confirmDelete && (
        <ConfirmModal
          title={t('queueCard.issues.deleteAllTitle')}
          message={t('queueCard.issues.deleteAllMessage', { failed: confirmDelete.failed, cancelled: confirmDelete.cancelled, printer: printerName })}
          confirmText={t('queueCard.issues.deleteAllConfirm')}
          variant="danger"
          isLoading={deleteAll.isPending}
          onConfirm={() => {
            if (demo) {
              confirmDelete.ids.forEach((id) => actions.remove.mutate(id));
              setConfirmDelete(null);
              return;
            }
            deleteAll.mutate(confirmDelete.ids);
          }}
          onCancel={() => setConfirmDelete(null)}
        >
          {/* The «only after a successful previous print» gate reads the newest unacknowledged failure among these
              rows; removing it is the operator's acknowledgement, and the dialog says what it releases. */}
          {confirmDelete.failed > 0 && <p className="text-sm text-yellow-700 dark:text-yellow-400">{t('queueCard.issues.deleteAllGate')}</p>}
        </ConfirmModal>
      )}
    </div>
  );
}
