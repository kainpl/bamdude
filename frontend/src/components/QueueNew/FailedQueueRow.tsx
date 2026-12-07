import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle, ChevronDown, ChevronRight, Package, Printer, RotateCcw, Trash2 } from 'lucide-react';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { failureText } from '../../utils/failureText';
import { formatDuration, type TimeFormat } from '../../utils/date';
import { QueuedImg } from '../QueuedImg';
import { ThumbnailHoverPreview } from '../ThumbnailHoverPreview';
import { BatchTag } from './QueueRow';
import { batchName, clockTime, rowName } from './format';
import { FAILED_ACCENT, type FailedEntry, type FailedGroup, type FailedRow } from './model';
import type { QueueActions } from './useQueueActions';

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

function Actions({ ids, actions, ownerIds, all = false }: { ids: number[]; actions: QueueActions; ownerIds: (number | null | undefined)[]; all?: boolean }) {
  const { t } = useTranslation();
  const { hasPermission, canModify } = useAuth();
  const canRetry = hasPermission('queue:update_all');
  const canRemove = ownerIds.every((owner) => canModify('queue', 'delete', owner));
  return (
    <div className="flex shrink-0 items-center gap-0.5">
      {canRetry && (
        <button type="button" disabled={actions.busy} onClick={() => ids.forEach((id) => actions.retry.mutate(id))}
          className="flex items-center gap-1 rounded px-2 py-1 text-xs font-medium text-bambu-green hover:bg-bambu-green/10 disabled:opacity-40"
          title={t(all ? 'queueNew.failed.retryAll' : 'queueNew.failed.retry')}>
          <RotateCcw className="h-3.5 w-3.5" />
          {t(all ? 'queueNew.failed.retryAll' : 'queueNew.failed.retry')}
        </button>
      )}
      {canRemove && (
        <button type="button" disabled={actions.busy} onClick={() => ids.forEach((id) => actions.remove.mutate(id))}
          className="rounded p-1.5 text-bambu-gray hover:bg-red-500/10 hover:text-red-500 disabled:opacity-40"
          title={t(all ? 'queueNew.failed.removeAll' : 'queueNew.failed.remove')} aria-label={t(all ? 'queueNew.failed.removeAll' : 'queueNew.failed.remove')}>
          <Trash2 className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}

function Pill() {
  const { t } = useTranslation();
  return <span className="shrink-0 rounded-full bg-red-500/15 px-2 py-0.5 text-[11px] font-medium text-red-700 dark:text-red-400">{t('queueNew.status.failed')}</span>;
}

function Frame({ nested, children }: { nested: boolean; children: ReactNode }) {
  return (
    <div className={`flex items-center gap-2 rounded-lg border border-red-500/30 px-2 py-1.5 ${nested ? 'bg-bambu-dark' : 'bg-red-500/5'}`}
      style={{ borderLeft: `3px solid ${FAILED_ACCENT}` }}>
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
  // A failed copy shown as its own row (batches not grouped) still names its batch.
  const shownTag = tag ?? (row.copies ? t('queueNew.copies', { name: batchName(item), count: row.copies }) : undefined);
  const reason = failureText(t, item.error_code, item.error_message, item.archive_id);
  const failedAt = item.completed_at ? Date.parse(item.completed_at) : NaN;
  return (
    <Frame nested={nested}>
      <Thumb row={row} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-white" title={rowName(item)}>{rowName(item)}</span>
          {shownTag && <BatchTag label={shownTag} color={FAILED_ACCENT} />}
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
          {showLane && (
            <span className="inline-flex items-center gap-1 text-bambu-gray-light">
              <Printer className="h-3 w-3" />
              {queue.printer_name}
            </span>
          )}
          {Number.isFinite(failedAt) && <span>{t('queueNew.failed.at', { time: clockTime(failedAt, timeFormat) })}</span>}
          {(item.print_time_seconds ?? 0) > 0 && <span>{formatDuration(item.print_time_seconds, t)}</span>}
          {item.plate_id != null && <span>{t('printModal.plateNumber', { number: item.plate_id })}</span>}
        </div>
        {reason && (
          <p className="mt-1 flex items-start gap-1 text-xs text-red-700 dark:text-red-400">
            <AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>{reason}</span>
          </p>
        )}
      </div>
      <Pill />
      <Actions ids={[item.id]} ownerIds={[item.created_by_id]} actions={actions} />
    </Frame>
  );
}

function FailedGroupRow({ group, actions, timeFormat, showLane }: { group: FailedGroup; actions: QueueActions; timeFormat: TimeFormat; showLane: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const head = group.rows[0];
  const count = group.rows.length;
  const name = batchName(head.item);
  const reasons = [...new Set(group.rows.map((row) => failureText(t, row.item.error_code, row.item.error_message, row.item.archive_id)).filter(Boolean))];
  return (
    <div className="rounded-lg border border-red-500/30 bg-red-500/5" style={{ borderLeft: `3px solid ${FAILED_ACCENT}` }}>
      <div className="flex items-center gap-2 px-2 py-1.5">
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} className="flex shrink-0 items-center text-bambu-gray hover:text-white"
          title={open ? t('queueCard.batch.collapse') : t('queueCard.batch.expand')}>
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <Thumb row={head} />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <button type="button" onClick={() => setOpen((v) => !v)} className="truncate text-left text-sm font-semibold text-white hover:underline">
              {t('queueNew.copies', { name, count })}
            </button>
            <BatchTag label={t('queueNew.failed.count', { count })} color={FAILED_ACCENT} />
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
            {showLane && (
              <span className="inline-flex items-center gap-1 text-bambu-gray-light">
                <Printer className="h-3 w-3" />
                {head.queue.printer_name}
              </span>
            )}
            {reasons.length === 1 && (
              <span className="inline-flex items-center gap-1 text-red-700 dark:text-red-400">
                <AlertCircle className="h-3 w-3" />
                {reasons[0]}
              </span>
            )}
          </div>
        </div>
        <Pill />
        <Actions all ids={group.rows.map((row) => row.item.id)} ownerIds={group.rows.map((row) => row.item.created_by_id)} actions={actions} />
      </div>
      {open && (
        <div className="space-y-1 border-t border-red-500/20 p-1.5 pl-3">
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
