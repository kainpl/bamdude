import { useState } from 'react';
import type { ComponentType } from 'react';
import { Link } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { CircleCheck, Loader2, PackagePlus, Palette, Play, PowerOff, ShieldAlert, SquareStack } from 'lucide-react';
import { api } from '../api/client';
import type { QueueTodo, QueueTodoEntry, QueueTodoFilament, QueueTodoGroup, QueueTodoJob, QueueTodoKind } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { usePlateDefects } from '../hooks/usePlateDefects';
import { invalidatePrinterFleet } from '../utils/printerFleetInvalidation';
import { invalidateQueueViews } from '../utils/queryInvalidation';
import { formatWeight } from '../utils/weight';
import { ConfirmModal } from './ConfirmModal';
import { PlateClearedIcon } from './icons/PlateClearedIcon';
import { PlateDefectsRow } from './PlateDefectsRow';

const KIND_ICON: Record<QueueTodoKind, ComponentType<{ className?: string }>> = {
  plate_clear: PlateClearedIcon,
  plate_changer_empty: SquareStack,
  load_filament: Palette,
  start_staged: Play,
  sensor_interlock: ShieldAlert,
  power_on_failed: PowerOff,
};

const KIND_TEXT_KEY: Record<QueueTodoKind, string> = {
  plate_clear: 'queueTodo.kind.plateClear',
  plate_changer_empty: 'queueTodo.kind.plateChangerEmpty',
  load_filament: 'queueTodo.kind.loadFilament',
  start_staged: 'queueTodo.kind.startStaged',
  sensor_interlock: 'queueTodo.kind.sensorInterlock',
  power_on_failed: 'queueTodo.kind.powerOnFailed',
};

const ACTION = 'flex items-center gap-1.5 px-3 py-1.5 min-h-[36px] text-sm rounded-md bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 disabled:opacity-50 disabled:cursor-not-allowed';

/** A printer's card on the Printers page, as a queue row's printer links to it. */
const printerCard = (id: number) => `/#printer-${id}`;

/** «Not enough PLA Red: A2 has 12 g, the job needs 30 g» -- the tray and the amounts left out when not known. */
function shortText(t: TFunction, f: QueueTodoFilament): string {
  const filament = [f.type, f.color_name].filter(Boolean).join(' ');
  const trays = f.short_trays ?? [];
  if (trays.length === 0) return t('queueTodo.short.plain', { filament });
  const slots = trays.map((tray) => tray.slot).join(' + ');
  const [tray] = trays;
  if (trays.length > 1 || typeof tray.remaining_grams !== 'number') return t('queueTodo.short.in', { filament, slots });
  const remaining = formatWeight(tray.remaining_grams, t);
  return typeof f.required_grams === 'number'
    ? t('queueTodo.short.hasGramsNeeds', { filament, slots, remaining, required: formatWeight(f.required_grams, t) })
    : t('queueTodo.short.hasGrams', { filament, slots, remaining });
}

/** The plate's answer, as the queue's finished row gives it: the print's defects travel with «Plate is clear». */
function PlateClearAction({ printerId }: { printerId: number }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const defects = usePlateDefects(printerId, true);
  const clearPlate = useMutation({
    mutationFn: () => api.clearPlate(printerId, defects.body()),
    onSuccess: (result) => {
      defects.afterAnswer(result.ledger_refused_parts);
      showToast(t('queue.clearPlateSuccess'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
      defects.afterFailedAnswer();
    },
  });
  const canAnswer = hasPermission('printers:clear_plate');
  return (
    <div className="space-y-1.5">
      <PlateDefectsRow defects={defects} compact />
      <button type="button" onClick={() => defects.answer(() => clearPlate.mutate())} className={ACTION}
        disabled={clearPlate.isPending || !canAnswer}
        data-hint={canAnswer ? undefined : t('queueTodo.noPlatePermission')} data-testid="todo-plate-clear">
        {clearPlate.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <CircleCheck className="w-4 h-4" />}
        {t('queue.clearPlateShort')}
      </button>
    </div>
  );
}

/** A plate changer refilled and its bin emptied: the same call, right and question as the printer card's chip. */
function RefillAction({ printerId, capacity }: { printerId: number; capacity: number | null }) {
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
    onError: (error: Error) => showToast(error.message || t('printers.plateChanger.refillFailed'), 'error'),
  });
  const canRefill = hasPermission('printers:clear_plate');
  return (
    <>
      <button type="button" onClick={() => setConfirm(true)} className={ACTION} disabled={!canRefill || refill.isPending}
        data-hint={canRefill ? undefined : t('queueTodo.noPlatePermission')} data-testid="todo-refill">
        {refill.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <PackagePlus className="w-4 h-4" />}
        {t('printers.plateChanger.refill')}
      </button>
      {/* At 0 the queue sends the printer nothing, so the reset never happens on a stray tap. */}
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

/** Start a staged job: a printer queue's row by its Start, an AutoQueue job by «Assign now» -- the rows' own calls. */
function StartActions({ jobs }: { jobs: QueueTodoJob[] }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const start = useMutation({
    mutationFn: async (job: QueueTodoJob) => {
      if (job.queue === 'printer') {
        await api.startQueueItem(job.id);
        return 'queueCard.toast.itemStarted';
      }
      const item = await api.assignAutoQueueNow(job.id);
      return item.status === 'pending' ? 'autoQueue.retryQueued' : 'autoQueue.assigned';
    },
    onSuccess: (key) => {
      invalidateQueueViews(queryClient);
      void queryClient.invalidateQueries({ queryKey: ['auto-queue'] });
      showToast(t(key), 'success');
    },
    onError: (err: Error) => {
      invalidateQueueViews(queryClient);
      showToast(err.message, 'error');
    },
  });
  return (
    <div className="flex flex-wrap gap-2 min-w-0">
      {jobs.map((job) => {
        const label = jobs.length > 1 ? `${t('queueTodo.start')}: ${job.name}` : t('queueTodo.start');
        return (
          <button key={`${job.queue}-${job.id}`} type="button" onClick={() => start.mutate(job)}
            disabled={!job.can_start || start.isPending} aria-label={label}
            data-hint={job.can_start ? undefined : t('queueTodo.noStartPermission')}
            className={`${ACTION} min-w-0 max-w-full`} data-testid="todo-start">
            <Play className="w-4 h-4 flex-shrink-0" />
            <span className="truncate">{label}</span>
          </button>
        );
      })}
    </div>
  );
}

function FilamentLine({ filament }: { filament: QueueTodoFilament }) {
  const { t } = useTranslation();
  const label = [filament.type, filament.color_name].filter(Boolean).join(' ');
  return (
    <li className="flex items-center gap-1.5 text-xs text-bambu-gray-light min-w-0">
      {filament.color && (
        <span data-testid="todo-swatch" role="img" data-hint={filament.color_name || filament.color}
          aria-label={filament.color_name || filament.color}
          className="inline-block flex-shrink-0 w-3.5 h-3.5 rounded-full border border-white/30"
          style={{ backgroundColor: filament.color }} />
      )}
      {filament.short
        ? <span data-testid="todo-short" className="min-w-0 break-words">{shortText(t, filament)}</span>
        : <span className="min-w-0 break-words">{label}</span>}
      {filament.no_stock && <span className="text-red-400" data-testid="todo-no-stock">({t('queueTodo.noStock')})</span>}
    </li>
  );
}

function EntryRow({ group, entry, onNavigate, onOpenQueue }: {
  group: QueueTodoGroup;
  entry: QueueTodoEntry;
  onNavigate?: () => void;
  onOpenQueue?: () => void;
}) {
  const { t } = useTranslation();
  const Icon = KIND_ICON[entry.kind];
  const jobs = entry.jobs;
  const modelPrinters = entry.kind === 'load_filament' && group.printer_id == null ? entry.printers : [];
  // Every filament of the entry is loaded but too little: a spool to replace, not one to load.
  const shortOnly = entry.kind === 'load_filament' && entry.filaments.length > 0 && entry.filaments.every((f) => f.short);
  const jobLabel = jobs.length > 2 ? t('queueTodo.jobCount', { count: jobs.length }) : jobs.map((j) => j.name).join(', ');

  let action: React.ReactNode = null;
  if (entry.kind === 'plate_clear' && group.printer_id != null) {
    action = <PlateClearAction printerId={group.printer_id} />;
  } else if (entry.kind === 'plate_changer_empty' && group.printer_id != null) {
    action = <RefillAction printerId={group.printer_id} capacity={entry.plate_capacity} />;
  } else if (entry.kind === 'start_staged') {
    action = <StartActions jobs={jobs} />;
  } else if (group.printer_id != null) {
    action = (
      <Link to={printerCard(group.printer_id)} onClick={onNavigate} className="text-sm text-bambu-green hover:underline">
        {t('queueTodo.openPrinter')}
      </Link>
    );
  } else if (onOpenQueue) {
    action = (
      <button type="button" onClick={onOpenQueue} className="text-sm text-bambu-green hover:underline">
        {t('queueTodo.openQueue')}
      </button>
    );
  } else {
    action = (
      <Link to={{ pathname: '/queue', search: '?view=list', hash: '#auto-queue' }} onClick={onNavigate}
        className="text-sm text-bambu-green hover:underline">
        {t('queueTodo.openQueue')}
      </Link>
    );
  }

  return (
    <li data-testid={`todo-entry-${entry.kind}`} className="flex items-start gap-3 py-2">
      <Icon className="w-5 h-5 mt-0.5 flex-shrink-0 text-yellow-500" />
      <div className="flex-1 min-w-0 space-y-1">
        <div className="text-sm text-white break-words">
          {modelPrinters.length > 0 ? (
            <>
              {t(shortOnly ? 'queueTodo.kind.replaceSpoolOn' : 'queueTodo.kind.loadFilamentOn')}{' '}
              {modelPrinters.map((p, i) => (
                <span key={p.id}>
                  {i > 0 && ` ${t('queueTodo.or')} `}
                  <Link to={printerCard(p.id)} onClick={onNavigate} className="text-bambu-green hover:underline">{p.name}</Link>
                </span>
              ))}
            </>
          ) : (
            t(shortOnly ? 'queueTodo.kind.replaceSpool' : KIND_TEXT_KEY[entry.kind])
          )}
        </div>
        {entry.kind === 'sensor_interlock' && entry.detail && (
          <div className="text-xs text-bambu-gray-light">{entry.detail}</div>
        )}
        {entry.kind === 'load_filament' && (
          <ul className="flex flex-wrap gap-x-3 gap-y-1">
            {entry.filaments.map((f, i) => <FilamentLine key={i} filament={f} />)}
          </ul>
        )}
        <div className="text-xs text-bambu-gray truncate max-w-full" data-hint={jobs.map((j) => j.name).join(', ')}>
          {jobLabel}
        </div>
        {action}
      </div>
    </li>
  );
}

interface QueueTodoListProps {
  todo: QueueTodo | undefined;
  /** Closes a surrounding panel when a link is followed. */
  onNavigate?: () => void;
  /** On the Queue page: «Open queue» switches to the list and scrolls to the AutoQueue instead of linking to it. */
  onOpenQueue?: () => void;
}

/** Everything the waiting queues need a person for, grouped by printer (upstream #3615, G02 N15). Nothing when empty. */
export function QueueTodoList({ todo, onNavigate, onOpenQueue }: QueueTodoListProps) {
  const { t } = useTranslation();
  if (!todo || todo.count === 0 || todo.groups.length === 0) return null;
  return (
    <div className="space-y-3 min-w-0" data-testid="queue-todo-list">
      {todo.groups.filter((group) => group.entries.length > 0).map((group) => {
        const model = group.target_model ?? group.printer_name;
        const title = group.printer_id != null
          ? group.printer_name
          : group.target_location
            ? t('queueTodo.anyModelAt', { model, location: group.target_location })
            : t('queueTodo.anyModel', { model });
        return (
          <section key={group.printer_id ?? `model-${group.target_model}-${group.target_location ?? ''}`}
            className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-3">
            <h3 className="text-sm font-semibold text-white mb-1 truncate" data-hint={title}>{title}</h3>
            <ul className="divide-y divide-bambu-dark-tertiary">
              {group.entries.map((entry, i) => (
                <EntryRow key={`${entry.kind}-${i}`} group={group} entry={entry} onNavigate={onNavigate} onOpenQueue={onOpenQueue} />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
