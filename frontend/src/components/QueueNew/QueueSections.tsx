import { useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Copy, ListPlus, Loader2, Pause, Play, Printer, Route, Sparkles, Upload } from 'lucide-react';
import { api } from '../../api/client';
import type { PrinterQueue, PrinterStatus, PrintQueueItem } from '../../api/client';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay } from '../../api/farmReadBudget';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { copyableItems, withCurrentPrint } from '../../lib/copyQueue';
import { formatDuration } from '../../utils/date';
import { modelCompatibility } from '../../utils/modelCompatibility';
import { mapModelCode } from '../../utils/printer';
import { invalidateQueueViews } from '../../utils/queryInvalidation';
import { queueResumePayload } from '../../utils/queueStatus';
import { CopyQueueModal } from '../CopyQueueModal';
import { LibraryPickerModal } from '../LibraryPickerModal';
import { PreviousFailureHold } from '../PreviousFailureHold';
import { QueueSequencer, type SequencedFile } from '../QueueSequencer';
import { entryStatus, freeInSeconds, ISSUE_STATUSES, totalGrams, type IssueStatus, type Section } from './model';

const ISSUE_COUNT_TONE: Record<IssueStatus, string> = {
  skipped: 'text-yellow-700 dark:text-yellow-400',
  cancelled: 'text-bambu-gray',
  failed: 'text-red-700 dark:text-red-400',
};
import { useDemoMode, useDemoQueueControl } from './demoMode';
import { StatusBadge } from './StatusBadge';
import { useFileDrop } from './useFileDrop';

/** In the demo a farm command is answered, not sent: the printers and queues are real. */
function useFarmCommand() {
  const demo = useDemoMode();
  const { t } = useTranslation();
  const { showToast } = useToast();
  return (run: () => void) => () => (demo ? showToast(t('queueNew.demo.blocked'), 'info') : run());
}

function HeaderButton({ title, onClick, disabled, children }: { title: string; onClick: () => void; disabled?: boolean; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} title={title} aria-label={title}
      className="rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40">
      {children}
    </button>
  );
}

/** Folds a section down to its header, or opens it again. */
function CollapseButton({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const { t } = useTranslation();
  const title = collapsed ? t('common.expand') : t('common.collapse');
  return (
    <button type="button" onClick={onToggle} title={title} aria-label={title} aria-expanded={!collapsed}
      className="-ml-1 flex shrink-0 items-center rounded p-0.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white">
      {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
    </button>
  );
}

function DropOverlay({ dragging, uploading, title, hint }: { dragging: boolean; uploading: boolean; title: string; hint: string }) {
  const { t } = useTranslation();
  if (!dragging && !uploading) return null;
  return (
    <div className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center rounded-xl border-2 border-dashed border-bambu-green bg-bambu-green/10 backdrop-blur-sm">
      <div className="flex flex-col items-center gap-2 px-4 text-center">
        {uploading ? (
          <>
            <Loader2 className="h-8 w-8 animate-spin text-bambu-green" />
            <p className="text-sm font-medium text-white">{t('common.uploading')}</p>
          </>
        ) : (
          <>
            <Upload className="h-8 w-8 text-bambu-green" />
            <p className="text-sm font-medium text-white">{title}</p>
            <p className="text-xs text-bambu-green">{hint}</p>
          </>
        )}
      </div>
    </div>
  );
}

/** The figures beside a section's name: how many, how long until free, how much filament. */
function SectionFigures({ section, now }: { section: Section; now: number }) {
  const { t } = useTranslation();
  const count = section.active.length + section.rows.length;
  const seconds = freeInSeconds(section, now);
  const grams = totalGrams(section.rows);
  // The jobs below the queue, each state counted in its own colour.
  const below = (status: IssueStatus) => section.failed.filter((entry) => entryStatus(entry) === status)
    .reduce((sum, entry) => sum + (entry.kind === 'failedGroup' ? entry.rows.length : 1), 0);
  const failedPill = ISSUE_STATUSES.map((status) => {
    const n = below(status);
    return n > 0 && <span key={status} className={ISSUE_COUNT_TONE[status]}>{t(`queueNew.failed.count.${status}`, { count: n })}</span>;
  });
  if (count === 0) return <><span className="text-bambu-gray">{t('queueNew.emptyQueue')}</span>{failedPill}</>;
  return (
    <>
      <span className="text-bambu-gray">{t('queueNew.items', { count })}</span>
      <span className="text-bambu-gray"
        title={t(seconds == null ? 'queueNew.sumUnknown' : section.active.length ? 'queueNew.freeInHint' : 'queueNew.sumHint')}>
        {seconds != null ? formatDuration(seconds, t) : '—'}
      </span>
      {grams != null && <span className="text-bambu-gray">{t('queueNew.grams', { grams: Math.round(grams) })}</span>}
      {failedPill}
    </>
  );
}

const FRAME = 'relative overflow-hidden rounded-xl border border-bambu-dark-tertiary bg-bambu-dark-secondary/50 shadow-sm';
const HEADER = 'flex flex-wrap items-center gap-x-3 gap-y-1 bg-bambu-dark-secondary/80 px-2 py-1 text-xs';
/** The header's line above a body; a folded section is its header alone. */
const HEADER_OVER_BODY = 'border-b border-bambu-dark-tertiary';

/**
 * A printer's section: the old queue card's commands around the new rows — status, pause and
 * resume, AutoQueue routing, add from the library, copy the queue, drop files, the plate
 * answer, the previous-failure hold, the problems list and the archive counters.
 */
export function PrinterSection({ section, queue, status, now, collapsed, onToggleCollapsed, children }: {
  section: Section;
  queue: PrinterQueue;
  status: PrinterStatus | undefined;
  now: number;
  /** Folded down to its header (the viewer's choice, kept by the page). */
  collapsed: boolean;
  onToggleCollapsed: () => void;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canUpdate = hasPermission('queue:update_all');
  const canAdd = hasPermission('queue:create');
  const [pickerOpen, setPickerOpen] = useState(false);
  const [copyOpen, setCopyOpen] = useState(false);
  const [copyTargets, setCopyTargets] = useState<number[] | null>(null);
  const [sequenced, setSequenced] = useState<SequencedFile[] | null>(null);
  const printerModel = status?.effective_model || queue.printer_model;
  const demo = useDemoMode();
  const farm = useFarmCommand();
  const demoQueue = useDemoQueueControl();

  const { data: modelMatrix } = useQuery({
    queryKey: ['modelCompatibility'], queryFn: api.getModelCompatibility, staleTime: 60 * 60 * 1000,
  });
  const drop = useFileDrop({
    enabled: canAdd && !demo,
    refuse: (slicedFor) => modelCompatibility(slicedFor, printerModel, modelMatrix?.models) === 'incompatible'
      ? t('printers.incompatibleFile', { slicedFor, printerModel: mapModelCode(queue.printer_model) })
      : null,
    onQueued: setSequenced,
  });

  const toggleQueue = useMutation({
    mutationFn: (data: { status?: 'idle' | 'paused'; is_paused?: boolean; auto_distribute_eligible?: boolean }) => api.updateQueue(queue.id, data),
    onSuccess: () => {
      invalidateQueueViews(queryClient);
      showToast(t('queueCard.toast.statusUpdated'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  // Halted for either reason — the operator paused it, or it paused or faulted itself. One control releases both.
  const halted = queue.is_paused || queue.status === 'paused' || queue.status === 'error';

  const pending: PrintQueueItem[] = useMemo(() => section.rows.flatMap((row) => row.kind === 'printer' ? [row.item] : []), [section.rows]);
  const copySource = useMemo(
    () => withCurrentPrint(copyableItems([...section.active.map((row) => row.item), ...pending]), status),
    [section.active, pending, status],
  );

  const empty = section.finished.length + section.active.length + section.failed.length + section.rows.length === 0;
  // The demo's jobs are made up, so the farm's own previous-failure hold stays out of it.
  const showFarmState = !demo;
  const hasBody = !collapsed && (!empty || (showFarmState && !!queue.previous_print_failed) || queue.completed_count > 0);

  return (
    <section className={FRAME} data-live-status-printer-id={queue.printer_id} {...drop.handlers}>
      <div className={`${HEADER} ${hasBody ? HEADER_OVER_BODY : ''}`}>
        <CollapseButton collapsed={collapsed} onToggle={onToggleCollapsed} />
        <Link to={`/#printer-${queue.printer_id}`} title={t('queueCard.goToPrinter')}
          className="flex items-center gap-2 text-sm font-semibold text-white hover:text-bambu-green">
          <Printer className="h-4 w-4 text-bambu-green" />
          {queue.printer_name ?? `#${queue.printer_id}`}
        </Link>
        <SectionFigures section={section} now={now} />
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          <StatusBadge status={queue.status} />
          {queue.is_paused && (
            <span className="flex items-center gap-1 rounded bg-yellow-400/20 px-1.5 py-0.5 text-[10px] leading-tight text-yellow-700 dark:text-yellow-400">
              <Pause className="h-2.5 w-2.5" />
              {t('queueCard.pausedPill')}
            </span>
          )}
          {!queue.auto_distribute_eligible && (
            <span className="flex items-center gap-1 rounded bg-orange-400/20 px-1.5 py-0.5 text-[10px] leading-tight text-orange-700 dark:text-orange-400">
              <Route className="h-2.5 w-2.5" />
              {t('queueCard.autoDistributeOffPill')}
            </span>
          )}
          {canAdd && copySource.length > 0 && (
            <HeaderButton title={t('copyQueue.open')} onClick={farm(() => setCopyOpen(true))}><Copy className="h-4 w-4" /></HeaderButton>
          )}
          {canAdd && (
            <HeaderButton title={t('libraryPicker.open')} onClick={farm(() => setPickerOpen(true))}><ListPlus className="h-4 w-4" /></HeaderButton>
          )}
          <HeaderButton
            title={queue.auto_distribute_eligible ? t('queueCard.autoDistributeOn') : t('queueCard.autoDistributeOff')}
            disabled={toggleQueue.isPending || !canUpdate}
            onClick={farm(() => toggleQueue.mutate({ auto_distribute_eligible: !queue.auto_distribute_eligible }))}>
            <Route className={`h-4 w-4 ${queue.auto_distribute_eligible ? '' : 'text-orange-400'}`} />
          </HeaderButton>
          <HeaderButton
            title={halted ? t('queueCard.resumeQueue') : t('queueCard.pauseQueue')}
            disabled={toggleQueue.isPending || !canUpdate}
            onClick={() => {
              const data = halted ? queueResumePayload(queue.status) : { is_paused: true };
              // The demo pauses and resumes its own copy of the queue.
              if (demoQueue) demoQueue(queue.id, data);
              else toggleQueue.mutate(data);
            }}>
            {toggleQueue.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : halted ? <Play className="h-4 w-4" /> : <Pause className="h-4 w-4" />}
          </HeaderButton>
        </div>
      </div>
      {hasBody && <div className="space-y-2 p-2">
        {showFarmState && <PreviousFailureHold queue={queue} />}
        {children}
        {!empty || queue.completed_count > 0 ? (
          <Link to={`/archives?printer=${queue.printer_id}`} title={t('queueCard.footer.viewArchivesTitle')}
            className="block pt-1 text-xs text-bambu-gray transition-colors hover:text-white">
            {t('queueCard.footer.pending', { count: queue.pending_count })}
            {' · '}
            {t('queueCard.footer.done', { count: queue.completed_count })}
            {queue.failed_count > 0 && <>{' · '}{t('queueCard.footer.failed', { count: queue.failed_count })}</>}
            {queue.cancelled_count > 0 && <>{' · '}{t('queueCard.footer.cancelled', { count: queue.cancelled_count })}</>}
          </Link>
        ) : null}
      </div>}
      <DropOverlay dragging={drop.dragging} uploading={drop.uploading} title={t('queueCard.dropToQueue')} hint={t('queueCard.dropToQueueHint')} />
      {copyOpen && (
        <CopyQueueModal
          source={queue}
          items={copySource}
          onCancel={() => setCopyOpen(false)}
          onConfirm={(files, printerIds) => {
            setCopyOpen(false);
            setCopyTargets(printerIds);
            setSequenced(files);
          }}
        />
      )}
      {pickerOpen && (
        <LibraryPickerModal
          printerModel={printerModel}
          targetName={queue.printer_name ?? `#${queue.printer_id}`}
          onCancel={() => setPickerOpen(false)}
          onConfirm={(files) => {
            setPickerOpen(false);
            setSequenced(files);
          }}
        />
      )}
      {sequenced && (
        <QueueSequencer
          files={sequenced}
          initialSelectedPrinterIds={copyTargets ?? [queue.printer_id]}
          lockPrinterSelection
          lockDispatchMode
          onDone={() => {
            setSequenced(null);
            setCopyTargets(null);
            invalidateQueueViews(queryClient);
          }}
        />
      )}
    </section>
  );
}

/** The AutoQueue's section: add from the library, drop files, the shortest-first note and the archive totals. */
export function AutoSection({ section, now, shortestFirst, collapsed, onToggleCollapsed, listState = 'ready', children }: {
  section: Section;
  /** Whether the AutoQueue's list has arrived: a list the page does not have is not an empty queue. */
  listState?: 'loading' | 'unavailable' | 'ready';
  now: number;
  shortestFirst: boolean;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canAdd = hasPermission('queue:create');
  const demo = useDemoMode();
  const farm = useFarmCommand();
  const [pickerOpen, setPickerOpen] = useState(false);
  const [sequenced, setSequenced] = useState<SequencedFile[] | null>(null);
  // The AutoQueue has no machine to compare against: each item's target is its own file's model.
  const drop = useFileDrop({ enabled: canAdd && !demo, onQueued: setSequenced });
  const { data: stats } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['auto-queue', 'stats'],
    queryFn: ({ signal }) => farmRead('auto-queue-stats', signal, owned => api.getAutoQueueStats(owned)),
    refetchInterval: query => farmPollInterval(15_000, query),
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });

  return (
    <section id="auto-queue" className={FRAME} {...drop.handlers}>
      <div className={`${HEADER} ${collapsed ? '' : HEADER_OVER_BODY}`}>
        <CollapseButton collapsed={collapsed} onToggle={onToggleCollapsed} />
        <span className="flex items-center gap-2 text-sm font-semibold text-white">
          <Sparkles className="h-4 w-4 text-bambu-green" />
          {t('autoQueue.title')}
        </span>
        <SectionFigures section={section} now={now} />
        <div className="ml-auto flex items-center gap-1.5">
          {canAdd && (
            <HeaderButton title={t('libraryPicker.open')} onClick={farm(() => setPickerOpen(true))}><ListPlus className="h-4 w-4" /></HeaderButton>
          )}
        </div>
      </div>
      {!collapsed && <div className="space-y-2 p-2">
        {listState !== 'ready' ? (
          <p role={listState === 'unavailable' ? 'alert' : 'status'}
            className={`text-xs ${listState === 'unavailable' ? 'text-amber-700 dark:text-amber-400' : 'italic text-bambu-gray'}`}>
            {t(listState === 'unavailable' ? 'autoQueue.listUnavailable' : 'autoQueue.listLoading')}
          </p>
        ) : section.rows.length === 0 && <p className="text-xs italic text-bambu-gray">{t('autoQueue.emptyHint')}</p>}
        {shortestFirst && section.rows.length > 0 && <p className="text-[11px] italic text-bambu-gray">{t('autoQueue.sjfOrderHint')}</p>}
        {children}
        {!demo && stats && stats.total_count > 0 && (
          <p className="pt-1 text-xs text-bambu-gray">
            {t('autoQueue.stats.done', { count: stats.completed_count })}
            {stats.failed_count > 0 && <>{' · '}{t('autoQueue.stats.failed', { count: stats.failed_count })}</>}
            {stats.cancelled_count > 0 && <>{' · '}{t('autoQueue.stats.cancelled', { count: stats.cancelled_count })}</>}
          </p>
        )}
      </div>}
      <DropOverlay dragging={drop.dragging} uploading={drop.uploading} title={t('autoQueue.dropToAuto')} hint={t('autoQueue.dropToAutoHint')} />
      {pickerOpen && (
        <LibraryPickerModal
          targetName={t('autoQueue.title')}
          onCancel={() => setPickerOpen(false)}
          onConfirm={(files) => {
            setPickerOpen(false);
            setSequenced(files);
          }}
        />
      )}
      {sequenced && (
        <QueueSequencer
          files={sequenced}
          initialDispatchMode="auto"
          lockDispatchMode
          lockAutoTarget
          onDone={() => {
            setSequenced(null);
            void queryClient.invalidateQueries({ queryKey: ['auto-queue'] });
            invalidateQueueViews(queryClient);
          }}
        />
      )}
    </section>
  );
}
