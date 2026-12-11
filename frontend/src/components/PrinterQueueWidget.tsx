import { QueueDuration } from './QueueDuration';
import { useEffect } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Clock, Calendar, ChevronRight, Loader2, CircleCheck, RotateCcw } from 'lucide-react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { formatDateTime, formatRelativeTime, parseUTCDate } from '../utils/date';
import { usePlateDefects } from '../hooks/usePlateDefects';
import { PlateDefectsRow } from './PlateDefectsRow';
import { usePrinterQueueRows } from '../hooks/FarmQueueScope';
import { ModelCompatChip } from './ModelCompatChip';

interface PrinterQueueWidgetProps {
  printerId: number;
  printerModel?: string | null;
  printerState?: string | null;
  awaitingPlateClear?: boolean;
  // Whether Repeat has a finished row to re-arm — the backend's
  // `repeat_available`. Absent (older backend) means "don't hide it".
  repeatAvailable?: boolean;
  requirePlateClear?: boolean;
  acceptsAutoQueue?: boolean;
}

export function PrinterQueueWidget({ printerId, printerModel, printerState, awaitingPlateClear, repeatAvailable, acceptsAutoQueue }: PrinterQueueWidgetProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const { data: queue } = usePrinterQueueRows(printerId, 'pending');

  // A hold already exists independently of the setting for future prints.
  const gateArmed = (printerState === 'FINISH' || printerState === 'FAILED') && !!awaitingPlateClear;
  // Split into auto-dispatchable vs staged (manual_start) items. Read up here
  // because the waiting-print query is gated on it: the counters live inside the
  // `needsClearPlate` block, which also needs a non-empty auto queue, so a gate
  // armed over an empty queue used to issue one GET per card that nobody read.
  const autoDispatchQueue = queue?.filter(item => !item.manual_start) ?? [];
  const totalPending = queue?.length || 0;
  // The print the gate is about, with its part rows — fetched only while the
  // block is on screen, and the counters live in the hook so both answers can
  // carry them (the printer card's yellow pair and the Queue page share it).
  const plateDefects = usePlateDefects(printerId, gateArmed && autoDispatchQueue.length > 0);

  // The other answer to a full plate — see services/plate_hold on the backend.
  const repeatPrintMutation = useMutation({
    mutationFn: () => api.repeatPrint(printerId, plateDefects.repeatBody()),
    onSuccess: (result) => {
      showToast(t('queue.repeatPrintSuccess'), 'success');
      plateDefects.afterAnswer(result.ledger_refused_parts);
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
      plateDefects.afterFailedAnswer();
    },
  });

  const clearPlateMutation = useMutation({
    mutationFn: () => api.clearPlate(printerId, plateDefects.body()),
    onSuccess: (result) => {
      showToast(t('queue.clearPlateSuccess'), 'success');
      plateDefects.afterAnswer(result.ledger_refused_parts);
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
      plateDefects.afterFailedAnswer();
    },
  });

  // Reset mutation state when printer starts a new print cycle so the button
  // is clickable again when the next print finishes (fixes upstream #912)
  useEffect(() => {
    if (printerState !== 'FINISH' && printerState !== 'FAILED') {
      clearPlateMutation.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [printerState]);

  if (totalPending === 0) {
    return null;
  }

  // The job that will really start next — what the scheduler starts: the first row
  // in queue order that is neither staged (manual start) nor scheduled for later
  // (G03 E8). With none, what starts by itself first is the auto row due earliest;
  // with none of those either, only staged rows wait, and the card says so.
  const nowMs = Date.now();
  const dueAt = (scheduled: string | null | undefined) => parseUTCDate(scheduled)?.getTime() ?? null;
  const startable = queue?.find(item => {
    const at = dueAt(item.scheduled_time);
    return !item.manual_start && (at === null || at <= nowMs);
  });
  const laterAuto = startable ? undefined
    : [...autoDispatchQueue].sort((a, b) => (dueAt(a.scheduled_time) ?? 0) - (dueAt(b.scheduled_time) ?? 0))[0];
  const nextItem = startable ?? laterAuto ?? queue?.[0];
  const heading = startable ? t('queue.nextInQueue')
    : laterAuto?.scheduled_time
      ? t(acceptsAutoQueue ? 'queue.nextScheduledWithAutoQueue' : 'queue.nextScheduled', {
          time: formatDateTime(laterAuto.scheduled_time, 'system', 'system',
            { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
        })
      : t(acceptsAutoQueue ? 'queue.nextStagedWithAutoQueue' : 'queue.nextStaged');
  // Only prompt "Clear Plate & Start Next" when there are auto-dispatchable items
  const needsClearPlate = gateArmed && autoDispatchQueue.length > 0;

  if (needsClearPlate) {
    const displayItem = nextItem;
    return (
      <div className="mb-3 p-3 bg-bambu-dark rounded-lg border border-yellow-400/30">
        <div className="flex items-center gap-3 mb-2">
          <Calendar className="w-5 h-5 text-yellow-600 dark:text-yellow-400 flex-shrink-0" />
          <div className="min-w-0 flex-1">
            <p className="text-xs text-bambu-gray">{heading}</p>
            <p className="text-sm text-white truncate" data-hint={displayItem?.archive_name || displayItem?.library_file_name || undefined}>
              {displayItem?.archive_name || displayItem?.library_file_name || t('common.fileNumber', { id: displayItem?.archive_id || displayItem?.library_file_id })}
            </p>
            <ModelCompatChip fileModel={displayItem?.sliced_for_model} targetModel={printerModel} />
          </div>
          <QueueDuration seconds={displayItem?.print_time_seconds} />
          {totalPending > 1 && (
            <span className="text-xs px-1.5 py-0.5 bg-yellow-100 dark:bg-yellow-400/20 text-yellow-700 dark:text-yellow-400 rounded flex-shrink-0">
              +{totalPending - 1}
            </span>
          )}
        </div>
        <PlateDefectsRow defects={plateDefects} className="mb-2" />
        {clearPlateMutation.isSuccess ? (
          <div className="w-full py-2 px-3 rounded-lg bg-bambu-green/10 border border-bambu-green/20 text-bambu-green text-sm flex items-center justify-center gap-2">
            <CircleCheck className="w-4 h-4" />
            {t('queue.plateReady')}
          </div>
        ) : (
          <div className="flex gap-2">
            {repeatAvailable !== false && (
              <button
                onClick={() => plateDefects.answer(() => repeatPrintMutation.mutate())}
                disabled={repeatPrintMutation.isPending || !hasPermission('printers:clear_plate') || !plateDefects.repeatReady}
                className="flex-1 py-2 px-3 rounded-lg bg-bambu-green/20 border border-bambu-green/40 text-bambu-green hover:bg-bambu-green/30 transition-colors text-sm font-medium flex items-center justify-center gap-2 disabled:opacity-50"
              >
                {repeatPrintMutation.isPending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <RotateCcw className="w-4 h-4" />
                )}
                {plateDefects.repeatWithoutOrder ? t('orderFiling.repeatWithoutOrder') : t('queue.repeatPrint')}
              </button>
            )}
            <button
              onClick={() => plateDefects.answer(() => clearPlateMutation.mutate())}
              disabled={clearPlateMutation.isPending || !hasPermission('printers:clear_plate')}
              className="flex-1 py-2 px-3 rounded-lg bg-bambu-green/20 border border-bambu-green/40 text-bambu-green hover:bg-bambu-green/30 transition-colors text-sm font-medium flex items-center justify-center gap-2 disabled:opacity-50"
            >
              {clearPlateMutation.isPending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <CircleCheck className="w-4 h-4" />
              )}
              {t('queue.clearPlateShort')}
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <Link
      to="/queue"
      className="block mb-3 p-3 bg-bambu-dark rounded-lg hover:bg-bambu-dark-tertiary transition-colors"
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0 flex-1">
          <Calendar className="w-5 h-5 text-yellow-600 dark:text-yellow-400 flex-shrink-0" />
          <div className="min-w-0 flex-1">
            <p className="text-xs text-bambu-gray">{heading}</p>
            <p className="text-sm text-white truncate" data-hint={nextItem?.archive_name || nextItem?.library_file_name || undefined}>
              {nextItem?.archive_name || nextItem?.library_file_name || t('common.fileNumber', { id: nextItem?.archive_id || nextItem?.library_file_id })}
            </p>
            <ModelCompatChip fileModel={nextItem?.sliced_for_model} targetModel={printerModel} />
          </div>
        </div>
        <div className="flex items-center gap-2 flex-shrink-0">
          <QueueDuration seconds={nextItem?.print_time_seconds} />
          <span className="text-xs text-bambu-gray flex items-center gap-1">
            <Clock className="w-3 h-3" />
            {nextItem?.scheduled_time
              ? formatRelativeTime(nextItem.scheduled_time, 'system', t)
              : nextItem?.manual_start ? t('queueCard.manualStart') : t('time.waiting')}
          </span>
          {totalPending > 1 && (
            <span className="text-xs px-1.5 py-0.5 bg-yellow-100 dark:bg-yellow-400/20 text-yellow-700 dark:text-yellow-400 rounded">
              +{totalPending - 1}
            </span>
          )}
          <ChevronRight className="w-4 h-4 text-bambu-gray" />
        </div>
      </div>
    </Link>
  );
}
