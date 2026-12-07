import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { CircleCheck, Clock, Loader2, Package, Printer, RotateCcw } from 'lucide-react';
import { api, lacksMediaToken, withMediaToken } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { usePlateDefects } from '../../hooks/usePlateDefects';
import { getCurrencySymbol } from '../../utils/currency';
import { invalidateQueueViews } from '../../utils/queryInvalidation';
import { ArchiveFactsLine } from '../ArchiveFactsLine';
import { ArchiveOutcomeBadge } from '../ArchiveOutcomeBadge';
import { PlateDefectsRow } from '../PlateDefectsRow';
import { SwapHoldBadge } from '../SwapHoldBadge';
import { QueuedImg } from '../QueuedImg';
import { ThumbnailHoverPreview } from '../ThumbnailHoverPreview';
import { demoWaitingPrint, withDemoArchiveMarks } from './demoData';
import { useDemoMode } from './demoMode';
import { FAILED_ACCENT, type FinishedRow } from './model';

const WAITING_ACCENT = '#f59e0b';

/**
 * A printer's last print, done, while its plate waits for a person: what it was, and the plate's answer —
 * Repeat, Clear plate, the defects counters — where it is seen in either view, in place of the old card's
 * block. The rule is the Printers page's: the plate is answerable whenever the printer holds it, queue or no.
 */
export function FinishedPrintRow({ row, showLane }: { row: FinishedRow; showLane: boolean }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const demo = useDemoMode();
  const { queue, status } = row;
  const printerId = queue.printer_id;
  // The demo's finished print is made up: its plate holds made-up parts, nothing is read, and the answer
  // stays on the page.
  const madeUp = useMemo(
    () => demo
      ? demoWaitingPrint(status.current_archive_id ?? null, status.subtask_name || t('queueNew.finished.unnamed'), row.failed)
      : undefined,
    [demo, status.current_archive_id, status.subtask_name, row.failed, t],
  );
  const defects = usePlateDefects(printerId, !demo, madeUp);
  const [demoCleared, setDemoCleared] = useState(false);
  const [pictureFailed, setPictureFailed] = useState(false);

  const waiting = defects.waiting;
  // The print's archive: the held run's (the demo's made-up one names a real archive on its status).
  const archiveId = demo ? status.current_archive_id ?? null : waiting?.archive_id ?? null;
  const { data: readArchive } = useQuery({
    queryKey: ['archive', archiveId],
    queryFn: () => api.getArchive(archiveId!),
    enabled: archiveId != null,
    staleTime: 30_000,
  });
  // The demo shows every mark a finished row can carry, whatever the borrowed archive has.
  const archive = readArchive && demo ? withDemoArchiveMarks(readArchive) : readArchive;
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, staleTime: 60_000 });
  const currency = getCurrencySymbol(settings?.currency || 'USD');
  const name = archive?.print_name || waiting?.print_name || status.subtask_name || status.current_print || t('queueNew.finished.unnamed');
  const rawPicture = archiveId != null ? api.getArchiveThumbnail(archiveId) : status.cover_url ?? null;
  const picture = rawPicture && lacksMediaToken(rawPicture) ? withMediaToken(rawPicture) : rawPicture;
  const canAnswer = hasPermission('printers:clear_plate');

  const afterPlate = (refused: Parameters<typeof defects.afterAnswer>[0]) => {
    invalidateQueueViews(queryClient);
    void queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
    defects.afterAnswer(refused);
  };
  const repeatPrint = useMutation({
    mutationFn: () => api.repeatPrint(printerId, defects.repeatBody()),
    onSuccess: (result) => {
      afterPlate(result.ledger_refused_parts);
      showToast(t('queue.repeatPrintSuccess'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
      defects.afterFailedAnswer();
    },
  });
  const clearPlate = useMutation({
    mutationFn: () => api.clearPlate(printerId, defects.body()),
    onSuccess: (result) => {
      afterPlate(result.ledger_refused_parts);
      showToast(t('queue.clearPlateSuccess'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
      defects.afterFailedAnswer();
    },
  });
  const onRepeat = demo
    ? () => showToast(t('queueNew.demo.blocked'), 'info')
    : () => defects.answer(() => repeatPrint.mutate());
  const onClear = demo ? () => setDemoCleared(true) : () => defects.answer(() => clearPlate.mutate());
  const cleared = clearPlate.isSuccess || demoCleared;
  // A calibration run is answered «plate clear» only; Repeat needs a finished queue row to re-arm.
  const repeatable = status.repeat_available !== false && !waiting?.calibration;

  const button = 'flex flex-1 items-center justify-center gap-2 rounded-lg border border-bambu-green/40 bg-bambu-green/20 px-3 py-1.5 text-sm font-medium text-bambu-green hover:bg-bambu-green/30 disabled:opacity-50';

  // ⚠️ `@container`: the answer block reads the CARD's width, not the screen's — a wide card (the list,
  // a wide section) takes it into the free middle, between the print and its status; a narrow one keeps
  // it below, across the card. The block and the status take fixed columns there, so the dividers of
  // every finished card line up whatever the block holds or the status says.
  return (
    <div className="@container rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary"
      style={{ borderLeft: `3px solid ${row.failed ? FAILED_ACCENT : WAITING_ACCENT}` }}>
      <div className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-2 @4xl:grid-cols-[auto_minmax(0,1fr)_24rem_7rem]">
        <ThumbnailHoverPreview src={picture && !pictureFailed ? picture : null}
          className="my-1.5 ml-2 flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-md border border-bambu-dark-tertiary bg-bambu-dark">
          {picture && !pictureFailed
            ? <QueuedImg src={picture} alt="" className="h-full w-full object-contain" onError={() => setPictureFailed(true)} />
            : <Package className="h-5 w-5 text-bambu-gray/60" aria-hidden />}
        </ThumbnailHoverPreview>
        <div className="min-w-0 py-1.5">
          <div className="flex min-w-0 items-center gap-2">
            <span className="truncate text-sm font-semibold text-white" title={name}>{name}</span>
            {/* The archive's own marks: a swap file, a swap hold on its run, a result nobody checked yet. */}
            {archive?.swap_compatible && (
              <span className="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-700 dark:bg-amber-500/20 dark:text-amber-400">SWAP</span>
            )}
            {archive && <SwapHoldBadge extraData={archive.extra_data} className="shrink-0" />}
            {archive && <ArchiveOutcomeBadge unchecked={archive.outcome_unchecked} variant="row" />}
          </div>
          {archive && <ArchiveFactsLine archive={archive} currency={currency} />}
          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
            {showLane && (
              <span className="inline-flex items-center gap-1 text-bambu-gray-light">
                <Printer className="h-3 w-3" />
                {queue.printer_name}
              </span>
            )}
            {!cleared && (
              <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-400">
                <Clock className="h-3 w-3" />
                {t('queueNew.blocked.plate')}
              </span>
            )}
          </div>
        </div>
        <span className={`mr-2 shrink-0 justify-self-end rounded-full @4xl:mr-0 @4xl:justify-self-center px-2 py-0.5 text-[11px] font-medium @4xl:col-start-4 @4xl:row-start-1 ${row.failed
          ? 'bg-red-500/15 text-red-700 dark:text-red-400'
          : 'bg-amber-400/15 text-amber-700 dark:text-amber-300'}`}>
          {t(row.failed ? 'queueNew.status.failed' : 'queueNew.status.finished')}
        </span>
        <div className="col-span-full border-t border-bambu-dark-tertiary px-2 py-1.5 @4xl:col-span-1 @4xl:col-start-3 @4xl:row-start-1 @4xl:self-stretch @4xl:flex @4xl:flex-col @4xl:justify-center @4xl:border-t-0 @4xl:border-x"
          data-testid="finished-answer">
          {!cleared && <PlateDefectsRow defects={defects} className="mb-1.5" />}
          {cleared ? (
            <div className="flex w-full items-center justify-center gap-2 rounded-lg border border-bambu-green/20 bg-bambu-green/10 px-3 py-1.5 text-sm text-bambu-green">
              <CircleCheck className="h-4 w-4" />
              {t('queue.plateReady')}
            </div>
          ) : (
            <div className="flex gap-2">
              {repeatable && (
                <button type="button" onClick={onRepeat} className={button}
                  disabled={repeatPrint.isPending || !canAnswer || (!demo && !defects.repeatReady)}>
                  {repeatPrint.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <RotateCcw className="h-4 w-4" />}
                  {defects.repeatWithoutOrder ? t('orderFiling.repeatWithoutOrder') : t('queue.repeatPrint')}
                </button>
              )}
              <button type="button" onClick={onClear} className={button} disabled={clearPlate.isPending || !canAnswer}>
                {clearPlate.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <CircleCheck className="h-4 w-4" />}
                {t('queue.clearPlateShort')}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
