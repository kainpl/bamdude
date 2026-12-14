import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ChevronDown, ChevronRight, Package, RotateCcw, Trash2, Undo2 } from 'lucide-react';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { failureText, isStaleClaim } from '../../utils/failureText';
import type { PrintQueueItem } from '../../api/client';
import { AutoQueueReturnInfo } from '../AutoQueueReturnInfo';
import { formatDuration, type TimeFormat } from '../../utils/date';
import { QueuedImg } from '../QueuedImg';
import { ThumbnailHoverPreview } from '../ThumbnailHoverPreview';
import { BatchTag } from './QueueRow';
import { batchName, clockTime, rowName } from './format';
import { JobLabel } from './JobLabel';
import { FAILED_ACCENT, type FailedEntry, type FailedGroup, type FailedRow, type IssueStatus } from './model';
import type { QueueActions } from './useQueueActions';
import { PrinterLaneLink } from './PrinterLaneLink';
import { QueueSourceIndicator } from '../QueueSourceIndicator';

function Thumb({ row }: { row: FailedRow }) {
  const [broken, setBroken] = useState(false);
  const { item } = row;
  const src = item.archive_id != null && item.archive_thumbnail ? api.getArchiveThumbnail(item.archive_id) : null;
  return (
    <ThumbnailHoverPreview src={src && !broken ? src : null}
      className="flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-md border border-bambu-dark-tertiary bg-bambu-dark">
      {src && !broken
        ? <QueuedImg src={src} alt="" className="h-full w-full object-contain opacity-80" onError={() => setBroken(true)} />
        : <Package className="h-5 w-5 text-bambu-gray/60" aria-hidden />}
    </ThumbnailHoverPreview>
  );
}

/**
 * A failed or cancelled job the server will take back into its queue — the old card's «Problems» rule: never
 * one whose execution claim went stale, one returned to the AutoQueue, or one whose plate still waits for its answer.
 */
const retryable = (item: PrintQueueItem) =>
  !isStaleClaim(item.error_code) && item.returned_receipt_identity == null && !item.plate_answer_required;

const SKIPPED_ACCENT = '#eab308';
const CANCELLED_ACCENT = '#6b7280';

/** Each state's look: the failed red, the skipped yellow of the old card's block, the cancelled grey. */
const TONE: Record<IssueStatus, { accent: string; border: string; fill: string; divider: string; pill: string; text: string }> = {
  failed: {
    accent: FAILED_ACCENT, border: 'border-red-500/30', fill: 'bg-red-500/5', divider: 'border-red-500/20',
    pill: 'bg-red-500/15 text-red-700 dark:text-red-400', text: 'text-red-700 dark:text-red-400',
  },
  skipped: {
    accent: SKIPPED_ACCENT, border: 'border-yellow-500/30', fill: 'bg-yellow-500/5', divider: 'border-yellow-500/20',
    pill: 'bg-yellow-500/15 text-yellow-700 dark:text-yellow-400', text: 'text-yellow-700 dark:text-yellow-400',
  },
  cancelled: {
    accent: CANCELLED_ACCENT, border: 'border-bambu-dark-tertiary', fill: 'bg-bambu-dark-secondary', divider: 'border-bambu-dark-tertiary',
    pill: 'bg-bambu-gray/15 text-bambu-gray', text: 'text-bambu-gray',
  },
};

const statusOf = (item: PrintQueueItem) => item.status as IssueStatus;

export function FailedJobActions({ items, actions, all = false }: { items: PrintQueueItem[]; actions: QueueActions; all?: boolean }) {
  const { t } = useTranslation();
  const { hasPermission, canModify } = useAuth();
  const canUpdate = hasPermission('queue:update_all');
  const canRemove = items.every((item) => canModify('queue', 'delete', item.created_by_id));
  const skipped = statusOf(items[0]) === 'skipped';
  // A skipped job goes back as it was; a failed or cancelled one runs again. A job never sent to a printer,
  // returned to the AutoQueue, is not retried here.
  const offered = skipped ? items : items.filter((item) => item.return_kind !== 'unsent');
  const ids = (skipped ? offered : offered.filter(retryable)).map((item) => item.id);
  const plateFirst = ids.length === 0 && offered.some((item) => item.plate_answer_required);
  const label = skipped
    ? t(all ? 'queueNew.failed.unskipAll' : 'queueNew.failed.unskip')
    : t(all ? 'queueNew.failed.retryAll' : 'queueNew.failed.retry');
  const send = (id: number) => (skipped ? actions.unskip.mutate(id) : actions.retry.mutate(id));
  return (
    <div className="flex shrink-0 items-center gap-0.5">
      {canUpdate && offered.length > 0 && (
        <button type="button" disabled={actions.busy || ids.length === 0} onClick={() => ids.forEach(send)}
          className="flex items-center gap-1 rounded px-2 py-1 text-xs font-medium text-bambu-green hover:bg-bambu-green/10 disabled:opacity-40"
          data-hint={plateFirst ? t('queueCard.actions.answerPlateFirst') : label}>
          {skipped ? <Undo2 className="h-3.5 w-3.5" /> : <RotateCcw className="h-3.5 w-3.5" />}
          {label}
        </button>
      )}
      {canRemove && (
        <button type="button" disabled={actions.busy} onClick={() => items.forEach((item) => actions.remove.mutate(item.id))}
          className="rounded p-1.5 text-bambu-gray hover:bg-red-500/10 hover:text-red-500 disabled:opacity-40"
          data-hint={t(all ? 'queueNew.failed.removeAll' : 'queueNew.failed.remove')} aria-label={t(all ? 'queueNew.failed.removeAll' : 'queueNew.failed.remove')}>
          <Trash2 className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}

function Pill({ status }: { status: IssueStatus }) {
  const { t } = useTranslation();
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${TONE[status].pill}`}>{t(`queueNew.status.${status}`)}</span>;
}

function Frame({ status, nested, children }: { status: IssueStatus; nested: boolean; children: ReactNode }) {
  const tone = TONE[status];
  return (
    <div className={`flex items-center gap-2 rounded-lg border px-2 py-1.5 ${tone.border} ${nested ? 'bg-bambu-dark' : tone.fill}`}
      style={{ borderLeft: `3px solid ${tone.accent}` }}>
      {children}
    </div>
  );
}

export function FailedQueueRow({ row, actions, timeFormat, showLane, nested = false, tag }: {
  row: FailedRow;
  actions: QueueActions;
  timeFormat: TimeFormat;
  showLane: boolean;
  nested?: boolean;
  tag?: string;
}) {
  const { t } = useTranslation();
  const { item, queue } = row;
  const status = statusOf(item);
  const tone = TONE[status];
  // A copy shown as its own row (batches not grouped) still names its batch.
  const shownTag = tag ?? (row.copies ? t('queueNew.copies', { name: batchName(item), count: row.copies }) : undefined);
  const reason = status === 'skipped' ? '' : failureText(t, item.error_code, item.error_message, item.archive_id);
  // When it stopped: a failure's or a cancellation's moment; a skipped job never ran.
  const endedAt = status !== 'skipped' && item.completed_at ? Date.parse(item.completed_at) : NaN;
  return (
    <Frame status={status} nested={nested}>
      <Thumb row={row} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-white" data-hint={rowName(item)}>{rowName(item)}</span>
          <JobLabel label={item.label} />
          {shownTag && <BatchTag label={shownTag} color={tone.accent} />}
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
          {showLane && <PrinterLaneLink printerId={queue.printer_id} name={queue.printer_name ?? `#${queue.printer_id}`} />}
          {Number.isFinite(endedAt) && <span>{t(status === 'failed' ? 'queueNew.failed.at' : 'queueNew.failed.cancelledAt', { time: clockTime(endedAt, timeFormat) })}</span>}
          {(item.print_time_seconds ?? 0) > 0 && <span>{formatDuration(item.print_time_seconds, t)}</span>}
          {item.plate_id != null && <span>{t('printModal.plateNumber', { number: item.plate_id })}</span>}
          {/* The row keeps its stored file on purpose, so a retry has something to print: said where it is held. */}
          <QueueSourceIndicator state={item.source_storage} held className="h-3 w-3" />
        </div>
        {reason && (
          <p className={`mt-1 flex items-start gap-1 text-xs ${tone.text}`}>
            <AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>{reason}</span>
          </p>
        )}
        <AutoQueueReturnInfo returned={item.returned_receipt_identity != null} ordinal={item.return_ordinal} reason={item.return_refusal_code}
          kind={item.return_kind} autoItemId={item.returned_auto_item_id} />
      </div>
      <Pill status={status} />
      <FailedJobActions items={[item]} actions={actions} />
    </Frame>
  );
}

function FailedGroupRow({ group, actions, timeFormat, showLane }: { group: FailedGroup; actions: QueueActions; timeFormat: TimeFormat; showLane: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const head = group.rows[0];
  const count = group.rows.length;
  const name = batchName(head.item);
  const status = statusOf(head.item);
  const tone = TONE[status];
  const reasons = status === 'skipped' ? [] : [...new Set(group.rows.map((row) => failureText(t, row.item.error_code, row.item.error_message, row.item.archive_id)).filter(Boolean))];
  return (
    <div className={`rounded-lg border ${tone.border} ${tone.fill}`} style={{ borderLeft: `3px solid ${tone.accent}` }}>
      <div className="flex items-center gap-2 px-2 py-1.5">
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} className="flex shrink-0 items-center text-bambu-gray hover:text-white"
          data-hint={open ? t('queueCard.batch.collapse') : t('queueCard.batch.expand')} aria-label={open ? t('queueCard.batch.collapse') : t('queueCard.batch.expand')}>
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <Thumb row={head} />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <button type="button" onClick={() => setOpen((v) => !v)} className="truncate text-left text-sm font-semibold text-white hover:underline">
              {t('queueNew.copies', { name, count })}
            </button>
            <BatchTag label={t(`queueNew.failed.count.${status}`, { count })} color={tone.accent} />
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
            {showLane && <PrinterLaneLink printerId={head.queue.printer_id} name={head.queue.printer_name ?? `#${head.queue.printer_id}`} />}
            {reasons.length === 1 && (
              <span className={`inline-flex items-center gap-1 ${tone.text}`}>
                <AlertCircle className="h-3 w-3" />
                {reasons[0]}
              </span>
            )}
          </div>
        </div>
        <Pill status={status} />
        <FailedJobActions all items={group.rows.map((row) => row.item)} actions={actions} />
      </div>
      {open && (
        <div className={`space-y-1 border-t p-1.5 pl-3 ${tone.divider}`}>
          {group.rows.map((row) => (
            <FailedQueueRow key={row.key} row={row} actions={actions} timeFormat={timeFormat} showLane={false} nested
              tag={t('queueNew.copies', { name, count })} />
          ))}
        </div>
      )}
    </div>
  );
}

export function FailedEntries({ entries, actions, timeFormat, showLane }: { entries: FailedEntry[]; actions: QueueActions; timeFormat: TimeFormat; showLane: boolean }) {
  return (
    <>
      {entries.map((entry) => entry.kind === 'failedGroup'
        ? <FailedGroupRow key={entry.key} group={entry} actions={actions} timeFormat={timeFormat} showLane={showLane} />
        : <FailedQueueRow key={entry.key} row={entry} actions={actions} timeFormat={timeFormat} showLane={showLane} />)}
    </>
  );
}
