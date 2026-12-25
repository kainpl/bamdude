import { useState } from 'react';
import { Link } from 'react-router';
import { Loader2, PackagePlus, SquareStack } from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type PrinterQueue } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { invalidatePrinterFleet } from '../utils/printerFleetInvalidation';
import { invalidateQueueViews } from '../utils/queryInvalidation';
import { ConfirmModal } from './ConfirmModal';

/**
 * A swap printer's plate changer refilled and its bin emptied (upstream #3575): the printer card's call, right and
 * question. At 0 the queue sends the printer nothing, so the reset always asks first.
 */
export function PlateRefillButton({ printerId, capacity, className, iconClassName = 'w-4 h-4', testId }: {
  printerId: number;
  capacity: number | null;
  className: string;
  iconClassName?: string;
  testId?: string;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const refill = useMutation({
    mutationFn: () => api.refillPlates(printerId),
    onSuccess: (updated) => {
      showToast(t('printers.plateChanger.refilledToast', { capacity: updated.plate_capacity }));
      void invalidatePrinterFleet(queryClient);
      invalidateQueueViews(queryClient);
    },
    onError: (error: Error) => {
      showToast(error.message || t('printers.plateChanger.refillFailed'), 'error');
      // Refused: what the page shows is out of date.
      void invalidatePrinterFleet(queryClient);
      invalidateQueueViews(queryClient);
    },
  });
  const canRefill = hasPermission('printers:clear_plate');
  return (
    <>
      <button type="button" onClick={() => setConfirm(true)} className={className} disabled={!canRefill || refill.isPending}
        data-hint={canRefill ? undefined : t('queueTodo.noPlatePermission')} data-testid={testId}>
        {refill.isPending ? <Loader2 className={`${iconClassName} animate-spin`} /> : <PackagePlus className={iconClassName} />}
        {t('printers.plateChanger.refill')}
      </button>
      {confirm && (
        <ConfirmModal
          title={t('printers.plateChanger.refillConfirmTitle')}
          message={t('printers.plateChanger.refillConfirmMessage', { capacity })}
          confirmText={t('printers.plateChanger.refill')}
          variant="warning"
          onConfirm={() => {
            refill.mutate();
            setConfirm(false);
          }}
          onCancel={() => setConfirm(false)}
        />
      )}
    </>
  );
}

const SMALL_REFILL = 'flex-shrink-0 px-2 py-1 rounded bg-red-500/15 text-red-700 dark:text-red-400 hover:bg-red-500/25 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1 font-medium';

/** The header's mark: this printer's queue waits for plates. */
export function PlateChangerPill() {
  const { t } = useTranslation();
  return (
    <span className="flex items-center gap-1 rounded bg-red-500/20 px-1.5 py-0.5 text-[10px] leading-tight text-red-700 dark:text-red-400"
      data-hint={t('queue.plateChanger.note')} data-testid="queue-plate-changer-pill">
      <SquareStack className="h-2.5 w-2.5" />
      {t('printers.plateChanger.empty')}
    </span>
  );
}

/**
 * The printer's plate changer is empty: its own queue waits and AutoQueue passes it over until a person refills it.
 * Its queue may well be empty, so the note says why nothing goes there. The flag is the server's
 * (`PrinterQueue.plate_changer_empty`, the dispatch's own rule); nothing here decides it.
 */
export function PlateChangerHold({ queue }: { queue: PrinterQueue | undefined }) {
  const { t } = useTranslation();
  if (!queue?.plate_changer_empty) return null;
  return (
    <div className="p-3 rounded-lg border border-red-400/30 bg-red-500/5 flex items-start gap-2 text-xs" data-testid="queue-plate-changer-hold">
      <SquareStack className="w-4 h-4 flex-shrink-0 mt-0.5 text-red-600 dark:text-red-400" />
      <p className="min-w-0 flex-1 text-red-700 dark:text-red-400">{t('queue.plateChanger.note')}</p>
      <PlateRefillButton printerId={queue.printer_id} capacity={queue.plate_capacity ?? null} className={SMALL_REFILL} iconClassName="w-3 h-3" />
    </div>
  );
}

/**
 * The list view's strip: printers stand there only by their jobs, so one whose changer is empty and whose queue is
 * empty would not be seen at all. Each such printer is named with its refill.
 */
export function PlateChangerHolds({ queues }: { queues: readonly PrinterQueue[] }) {
  const { t } = useTranslation();
  const empty = queues.filter((queue) => queue.plate_changer_empty);
  if (empty.length === 0) return null;
  return (
    <div className="p-3 rounded-lg border border-red-400/30 bg-red-500/5 space-y-2 text-xs" data-testid="queue-plate-changer-holds">
      <p className="flex items-start gap-2 text-red-700 dark:text-red-400">
        <SquareStack className="w-4 h-4 flex-shrink-0 mt-0.5" />
        <span>{t('queue.plateChanger.listNote')}</span>
      </p>
      <ul className="flex flex-wrap gap-2 pl-6">
        {empty.map((queue) => (
          <li key={queue.id} className="flex items-center gap-2 rounded-md border border-red-400/20 bg-bambu-dark-secondary px-2 py-1">
            <Link to={`/#printer-${queue.printer_id}`} className="font-medium text-white hover:text-bambu-green">
              {queue.printer_name ?? `#${queue.printer_id}`}
            </Link>
            <PlateRefillButton printerId={queue.printer_id} capacity={queue.plate_capacity ?? null} className={SMALL_REFILL} iconClassName="w-3 h-3" />
          </li>
        ))}
      </ul>
    </div>
  );
}
