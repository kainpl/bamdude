import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Copy, Layers, Pause, Play, Square, Timer } from 'lucide-react';
import { api, withMediaToken } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { formatDuration, type TimeFormat } from '../../utils/date';
import { keepsOrderOnCopy } from '../../utils/workshopRights';
import { ConfirmModal } from '../ConfirmModal';
import { QueuedImg } from '../QueuedImg';
import { ThumbnailHoverPreview } from '../ThumbnailHoverPreview';
import { UsageProjection } from '../UsageProjection';
import { PreheatStartNowButton, PreheatTemperatures } from '../QueuePreheat';
import { formatCountdown, preheatProgress, preheatStageLabel, preheatTimedOutText, useSoakSecondsLeft } from '../../utils/queuePreheat';
import { useQueueRowPicture } from '../../hooks/useQueueRowPicture';
import { clockTime, rowName } from './format';
import { JobLabel } from './JobLabel';
import type { ActiveRow } from './model';
import type { QueueActions } from './useQueueActions';
import { PrinterLaneLink } from './PrinterLaneLink';

const PRINTING_ACCENT = '#00ae42';
const PAUSED_ACCENT = '#f59e0b';

function itemPicture(row: ActiveRow): string | null {
  const { item } = row;
  return item.archive_id != null && item.archive_thumbnail
    ? api.getArchiveThumbnail(item.archive_id)
    : item.library_file_id != null && item.library_file_thumbnail
      ? api.getLibraryFileThumbnailUrl(item.library_file_id)
      : null;
}

/** A print running now: what it is, how far it got, when it ends, and the printer's pause / resume / stop. */
export function ActivePrintRow({ row, actions, timeFormat, showLane, compact = false }: {
  compact?: boolean;
  row: ActiveRow;
  actions: QueueActions;
  timeFormat: TimeFormat;
  showLane: boolean;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [confirmStop, setConfirmStop] = useState(false);
  const [pictureFailed, setPictureFailed] = useState(false);
  const { item, queue, status } = row;
  const cover = status?.cover_url ? withMediaToken(status.cover_url) : null;
  const ownPicture = useQueueRowPicture(item.source_thumbnail && item.id > 0 ? item.id : null, itemPicture(row));
  const picture = cover ?? ownPicture;
  const paused = status?.state === 'PAUSE' || status?.state === 'PAUSED';
  // Progress, time and layers are live only while RUNNING or PAUSE: while the file is still being
  // sent the printer reports the job it ran before.
  const live = status?.state === 'RUNNING' || paused;
  // The job heating its printer before it starts (upstream #3839): the stage in place of the print's progress.
  const preheat = !live && status?.queue_preheat && status.queue_preheat.queue_item_id === item.id ? status.queue_preheat : null;
  const soakLeft = useSoakSecondsLeft(preheat);
  const preheatTimedOut = preheat ? preheatTimedOutText(preheat, t) : null;
  const progress = live
    ? Math.round(status?.progress ?? 0)
    : preheat
      ? Math.round(preheatProgress(preheat, status?.temperatures, soakLeft))
      : 0;
  const remaining = live && status?.remaining_time != null && status.remaining_time > 0 ? status.remaining_time * 60 : null;
  // The row's own name, its archive's. The printer's status names the run by its archive too, and only
  // for a viewer who may read it (live_projection.job_names); it serves a row with no name of its own.
  const ownName = item.archive_name || item.library_file_name;
  const name = ownName || (live && (status?.subtask_name || status?.current_print)) || rowName(item);
  const canControl = hasPermission('printers:control');
  // A copy of the print running now waits at the end of this printer's queue; a virtual row has no job to copy.
  const canClone = hasPermission('queue:create') && item.id > 0;
  const keepOrder = keepsOrderOnCopy(item.project_id, hasPermission, (item.project_status ?? 'active') === 'active');
  const cloneHint = `${t('queueCard.actions.clone')}${keepOrder ? '' : t('orderFiling.copySuffix')}`;
  const printerId = queue.printer_id;

  return (
    <div className={compact ? 'flex min-w-0 flex-1 items-center gap-1 rounded bg-bambu-dark pl-2'
      : 'flex items-center gap-2 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary px-2 py-1.5'}
      style={{ borderLeft: `3px solid ${paused ? PAUSED_ACCENT : PRINTING_ACCENT}` }}>
      {compact ? (
        <div className="flex min-w-0 flex-1 items-center gap-2 text-sm">
          <span className="truncate font-medium text-white" data-hint={name}>{name}</span>
          {live && <span className={paused ? 'text-amber-400' : 'text-bambu-green'}>{progress}%</span>}
          {preheat && <span className="whitespace-nowrap text-orange-400" data-testid="queue-row-preheat">{preheatStageLabel(preheat, t)}</span>}
          {live && !paused && row.endMs != null && (
            <span className="ml-auto whitespace-nowrap tabular-nums text-bambu-green">{clockTime(row.endMs, timeFormat)}</span>
          )}
        </div>
      ) : <>
      <ThumbnailHoverPreview src={picture && !pictureFailed ? picture : null}
        className="relative h-11 w-11 shrink-0 overflow-hidden rounded-md border border-bambu-dark-tertiary bg-bambu-dark">
        {picture && !pictureFailed && (
          <QueuedImg src={picture} alt="" className="h-full w-full object-contain" onError={() => setPictureFailed(true)} />
        )}
        {paused && (
          <div className="absolute inset-0 flex items-center justify-center bg-black/35">
            <Pause className="h-5 w-5 text-amber-400" fill="currentColor" />
          </div>
        )}
      </ThumbnailHoverPreview>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-white" data-hint={name}>{name}</span>
          <JobLabel label={item.label} />
          {item.source && item.source !== 'bamdude_queue' && (
            <span className="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[10px] font-medium text-amber-700 dark:bg-amber-500/20 dark:text-amber-400">
              {t(`queue.source.${item.source}`)}
            </span>
          )}
        </div>
        <div className="mt-1 flex items-center gap-2">
          <div className="h-1.5 max-w-xs flex-1 rounded-full bg-bambu-dark-tertiary">
            <div className={`h-1.5 rounded-full ${paused ? 'bg-amber-400' : preheat ? 'bg-orange-400' : 'bg-bambu-green'}`} style={{ width: `${progress}%` }} />
          </div>
          <span className="shrink-0 text-xs font-medium tabular-nums text-white">
            {preheat ? (soakLeft != null ? t('printers.queuePreheat.soakLeft', { time: formatCountdown(soakLeft) }) : '') : `${progress}%`}
          </span>
        </div>
        {preheat && (
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs" data-testid="queue-row-preheat-line">
            {preheatTimedOut ? (
              <span className="min-w-0 truncate text-amber-600 dark:text-amber-400" data-hint={preheatTimedOut}>{preheatTimedOut}</span>
            ) : (
              <PreheatTemperatures preheat={preheat} temperatures={status?.temperatures} className="text-bambu-gray" />
            )}
            <PreheatStartNowButton preheat={preheat} />
          </div>
        )}
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
          {showLane && <PrinterLaneLink printerId={queue.printer_id} name={queue.printer_name ?? `#${queue.printer_id}`} />}
          {remaining != null && (
            <span className="inline-flex items-center gap-1" data-hint={t('queueNew.remaining')}>
              <Timer className="h-3 w-3" />
              {formatDuration(remaining, t)}
            </span>
          )}
          {row.endMs != null && live && (
            <span className="font-medium text-bambu-green">{t('queueNew.eta', { time: clockTime(row.endMs, timeFormat) })}</span>
          )}
          {live && status?.layer_num != null && status.total_layers != null && status.total_layers > 0 && (
            <span className="inline-flex items-center gap-1">
              <Layers className="h-3 w-3" />
              {status.layer_num}/{status.total_layers}
            </span>
          )}
        </div>
        {/* The printer card's live filament line. */}
        <UsageProjection printerId={printerId} printing={live} archiveId={status?.current_archive_id} />
      </div>
      <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${paused
        ? 'bg-amber-400/15 text-amber-700 dark:text-amber-300'
        : preheat
          ? 'bg-orange-400/15 text-orange-700 dark:text-orange-400'
          : 'bg-bambu-green/15 text-bambu-green'}`}>
        {preheat ? preheatStageLabel(preheat, t) : t(paused ? 'queueNew.status.paused' : 'queueNew.status.printing')}
      </span>
      </>}
      {(canClone || canControl) && (
        <div className="flex shrink-0 items-center gap-0.5">
          {canClone && (
            <button type="button" disabled={actions.busy} onClick={() => actions.clone.mutate({ id: item.id, keepOrder })}
              className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40"
              data-hint={cloneHint} aria-label={cloneHint}>
              <Copy className="h-4 w-4" />
            </button>
          )}
          {canControl && <>
            {paused ? (
              <button type="button" disabled={actions.busy} onClick={() => actions.resumePrint.mutate(printerId)}
                className="rounded p-1.5 text-bambu-green hover:bg-bambu-green/10 disabled:opacity-40"
                data-hint={t('queueCard.resumePrint')} aria-label={t('queueCard.resumePrint')}>
                <Play className="h-4 w-4" />
              </button>
            ) : (
              <button type="button" disabled={actions.busy} onClick={() => actions.pausePrint.mutate(printerId)}
                className="rounded p-1.5 text-yellow-700 hover:bg-yellow-500/10 disabled:opacity-40 dark:text-yellow-400"
                data-hint={t('queueCard.pausePrint')} aria-label={t('queueCard.pausePrint')}>
                <Pause className="h-4 w-4" />
              </button>
            )}
            <button type="button" disabled={actions.busy} onClick={() => setConfirmStop(true)}
              className="rounded p-1.5 text-red-700 hover:bg-red-500/10 disabled:opacity-40 dark:text-red-400"
              data-hint={t('queueCard.stopPrint')} aria-label={t('queueCard.stopPrint')}>
              <Square className="h-4 w-4" />
            </button>
          </>}
        </div>
      )}
      {confirmStop && (
        <ConfirmModal
          title={t('queueCard.stopPrint')}
          message={compact ? [queue.printer_name, name, t('queueCard.confirmStopPrint')].join(' · ') : t('queueCard.confirmStopPrint')}
          confirmText={t('queueCard.stopPrint')}
          variant="danger"
          onConfirm={() => {
            setConfirmStop(false);
            actions.stopPrint.mutate(printerId);
          }}
          onCancel={() => setConfirmStop(false)}
        />
      )}
    </div>
  );
}
