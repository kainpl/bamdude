import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Copy, Trash2, X } from 'lucide-react';
import type { PrinterForecast, QueueTodoEntry } from '../../api/client';
import { QueueWaitReason } from '../QueueWaitReason';
import { RowFilament } from './RowFilament';
import { useAuth } from '../../contexts/AuthContext';
import { keepsOrderOnCopy } from '../../utils/workshopRights';
import type { TimeFormat } from '../../utils/date';
import { ConfirmModal } from '../ConfirmModal';
import { ActivePrintRow } from './ActivePrintRow';
import { FailedJobActions } from './FailedQueueRow';
import { clockTime, rowName } from './format';
import { entryRows, type PrinterRow, type Section } from './model';
import type { QueueActions } from './useQueueActions';

interface Props {
  section: Section;
  actions: QueueActions;
  timeFormat: TimeFormat;
  onExpand: () => void;
  filtered: boolean;
  forecast?: PrinterForecast;
  runout?: QueueTodoEntry;
}

/** A folded printer still exposes its live controls and individual pending copies.
 * Use the visible entries, never the unfiltered lane, when searching by job. */
export function ConveyorSummary({ section, actions, timeFormat, onExpand, filtered, forecast, runout }: Props) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [cancel, setCancel] = useState<PrinterRow[]>([]);
  const canUpdate = hasPermission('queue:update_all');
  const canCreate = hasPermission('queue:create');
  const pending = section.entries.flatMap(entryRows).filter((row): row is PrinterRow => row.kind === 'printer');
  // Queue-aware ordering and the folded clock must use the same farm simulation.
  // A filtered subset or a blocked queue cannot promise a finish time.
  const freeAt = !filtered && !runout && pending.length > 0 && !pending.some(row => row.held || row.blocked)
    && forecast?.unknown_prints === 0 && forecast.free_seconds > 0 && forecast.free_at
    ? Date.parse(forecast.free_at) : NaN;
  const waiting = pending.find(row => row.item.waiting_reason);
  const issue = section.failed.at(-1);
  const problem = issue?.kind === 'failedGroup' ? issue.rows[0] : issue;
  // Nothing about now to show: the jobs take the whole row, so their names stay readable.
  const hasNow = section.active.length > 0 || section.finished.length > 0 || !!runout || !!problem;
  const name = section.queue?.printer_name ?? String(section.lane);
  const clear = t('queueNew.selection.cancelMessage', { count: pending.length });
  const button = 'shrink-0 rounded p-1.5 disabled:opacity-40';
  // A refresh while the confirmation is open must never target a newly arrived job.
  const stale = cancel.some((row) => !pending.some((current) => current.key === row.key));
  return (
    <div className="flex min-w-0 flex-[1_1_32rem] flex-wrap items-center gap-x-3 gap-y-1" data-testid="conveyor-summary">
      {hasNow && (
        <div className="flex min-w-0 flex-[1_1_15rem] flex-col gap-1" data-testid="conveyor-now">
          {section.active.map((row) => (
            <ActivePrintRow compact key={row.key} row={row} actions={actions} timeFormat={timeFormat} showLane={false} />
          ))}
          {runout && (
            <div className="break-words text-amber-700 dark:text-amber-400">
              <span>{t('queueTodo.kind.filamentRunout')}</span>
              {runout.filaments.map((f, i) => (
                <span key={i}> · {[f.type, f.color_name || f.color].filter(Boolean).join(' ')}</span>
              ))}
              {runout.detail && <span> · {runout.detail}</span>}
            </div>
          )}
          {section.finished.length > 0 && (
            <button type="button" className="truncate text-left text-amber-600 dark:text-amber-400" onClick={onExpand}>
              {t('queueNew.blocked.plate')}
            </button>
          )}
          {problem && (
            <div className="flex min-w-0 items-center gap-1">
              <button type="button" className="truncate text-left text-red-600 dark:text-red-400" onClick={onExpand}
                data-hint={rowName(problem.item)}>{rowName(problem.item)}</button>
              <FailedJobActions items={[problem.item]} actions={actions} />
            </div>
          )}
        </div>
      )}
      <div className="flex min-w-0 flex-[2_1_20rem] flex-wrap items-center gap-1">
        {!pending.length && <span className="text-bambu-gray">{t('queueNew.emptyQueue')}</span>}
        {pending.slice(0, 3).map((row) => {
          const { item } = row;
          const keepOrder = keepsOrderOnCopy(item.project_id, hasPermission, (item.project_status ?? 'active') === 'active');
          const copy = t('queueCard.actions.clone') + (keepOrder ? '' : t('orderFiling.copySuffix'));
          return (
            <div key={row.key} className="flex min-w-36 max-w-xs flex-1 items-center rounded bg-blue-500/15 pl-2 text-blue-700 dark:text-blue-200">
              <button type="button" onClick={onExpand} data-hint={rowName(item)} className="min-w-0 flex-1 text-left hover:underline">
                <span className="block truncate">{rowName(item)}</span>
                <span className="flex flex-wrap gap-x-1">
                  {item.filaments?.map((filament, index) => (
                    <RowFilament key={index} filament={filament} compact />
                  ))}
                </span>
              </button>
              {canCreate && (
                <button type="button" className={button + ' hover:bg-blue-500/20'} disabled={actions.busy}
                  data-hint={copy} aria-label={copy + ' · ' + rowName(item)}
                  onClick={() => actions.clone.mutate({ id: item.id, keepOrder })}>
                  <Copy className="h-4 w-4" />
                </button>
              )}
              {canUpdate && (
                <button type="button" className={button + ' hover:bg-red-500/20 hover:text-red-500'} disabled={actions.busy}
                  data-hint={t('queueCard.cancelItem')} aria-label={t('queueCard.cancelItem') + ' · ' + rowName(item)}
                  onClick={() => setCancel([row])}>
                  <X className="h-4 w-4" />
                </button>
              )}
            </div>
          );
        })}
        {/* One piece: a full line sends the count, the clock and the bin to the next one together. */}
        <div className="ml-auto flex shrink-0 items-center gap-1 empty:hidden">
          {pending.length > 3 && (
            <button type="button" onClick={onExpand} className="shrink-0 px-1 text-bambu-green"
              data-hint={t('common.expand')} aria-label={t('common.expand') + ' · ' + name}>+{pending.length - 3}</button>
          )}
          {forecast?.free_at && Number.isFinite(freeAt) && (
            <time dateTime={forecast.free_at} className="shrink-0 tabular-nums text-bambu-green" data-hint={t('queueNew.conveyorForecast')}>
              {clockTime(freeAt, timeFormat)}
            </time>
          )}
          {canUpdate && !filtered && pending.length > 1 && (
            <button type="button" className={button + ' text-bambu-gray hover:text-red-500'} disabled={actions.busy}
              data-hint={clear} aria-label={clear} onClick={() => setCancel(pending)}>
              <Trash2 className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>
      {waiting && (
        <div className="min-w-0 basis-full break-words text-purple-700 dark:text-purple-300">
          <button type="button" className="hover:underline" onClick={onExpand}>{rowName(waiting.item)}</button>
          {' · '}<QueueWaitReason item={waiting.item} printerId={section.queue?.printer_id} />
        </div>
      )}
      {canUpdate && cancel.length > 0 && (
        <ConfirmModal variant="danger" title={t('queueNew.selection.cancelTitle')}
          message={name + ' · ' + (cancel.length === 1 ? rowName(cancel[0].item) : t('queueNew.selection.cancelMessage', { count: cancel.length }))}
          confirmText={t('queueCard.cancelItem')} confirmDisabled={stale || actions.busy}
          onCancel={() => setCancel([])}
          onConfirm={() => {
            if (stale || actions.busy) return;
            for (const row of cancel) actions.cancel.mutate(row.item.id);
            setCancel([]);
          }} />
      )}
    </div>
  );
}
