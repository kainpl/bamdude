import { useState, type CSSProperties } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, ChevronRight, Copy, GripVertical, Pencil, Shuffle, Sparkles, Timer, Ungroup, Weight, X, Zap } from 'lucide-react';
import type { AutoQueueItem } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { formatDuration, type TimeFormat } from '../../utils/date';
import { keepsOrderOnCopy } from '../../utils/workshopRights';
import { ConfirmModal } from '../ConfirmModal';
import { SelectionBox } from '../SelectionBox';
import { totalGrams, totalSeconds, type Group, type PrinterRow, type Row } from './model';
import { batchName, rowName } from './format';
import { BatchTag, QueueRow, RowThumb, type DragHandle } from './QueueRow';
import type { QueueActions } from './useQueueActions';
import { PrinterLaneLink } from './PrinterLaneLink';

function rowWaits(row: Row): boolean {
  return row.kind === 'printer' ? row.held || row.blocked != null : !!row.item.waiting_reason;
}

export interface QueueGroupRowProps {
  group: Group;
  actions: QueueActions;
  timeFormat: TimeFormat;
  showLane: boolean;
  expanded: boolean;
  onToggleExpanded: () => void;
  isSelected: (row: Row) => boolean;
  onToggleSelect?: (rows: Row[]) => void;
  drag?: DragHandle;
  frameRef?: (node: HTMLElement | null) => void;
  style?: CSSProperties;
  edge: (row: Row) => { isFirst: boolean; isLast: boolean };
  onEdit: (row: Row) => void;
  onEditAutoGroup: (head: AutoQueueItem) => void;
}

export function QueueGroupRow({
  group, actions, timeFormat, showLane, expanded, onToggleExpanded, isSelected, onToggleSelect, drag, frameRef, style, edge, onEdit, onEditAutoGroup,
}: QueueGroupRowProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [confirmCancel, setConfirmCancel] = useState(false);
  const head = group.rows[0];
  const auto = head.kind === 'auto';
  const count = group.rows.length;
  const seconds = totalSeconds(group.rows);
  const grams = totalGrams(group.rows);
  const waiting = group.rows.filter(rowWaits).length;
  const allSelected = group.rows.every(isSelected);
  const someSelected = !allSelected && group.rows.some(isSelected);
  const canUpdate = hasPermission('queue:update_all');
  const canCreate = hasPermission('queue:create');
  const canAssign = hasPermission('queue:reorder');
  const canDelete = hasPermission('queue:delete_all');
  const name = batchName(head.item);
  const queueId = typeof group.lane === 'number' ? group.lane : null;
  const printerHead = head.kind === 'printer' ? (head as PrinterRow) : null;
  const keepOrder = printerHead
    ? keepsOrderOnCopy(printerHead.item.project_id, hasPermission, (printerHead.item.project_status ?? 'active') === 'active')
    : true;

  const cancelAll = () => {
    if (auto) {
      // Per-copy deletes, as the AutoQueue panel does: a split batch's other run must survive.
      for (const row of group.rows) actions.autoCancel.mutate(row.item.id);
    } else if (queueId != null) {
      actions.cancelBatch.mutate({ batchId: group.batchId, queueId });
    }
  };

  return (
    <div ref={frameRef} style={{ ...style, borderLeft: `3px solid ${group.accent}` }}
      // A folded AutoQueue batch answers for each of its jobs: a link to one of them lands on the batch.
      data-auto-jobs={auto ? group.rows.map((row) => row.item.id).join(' ') : undefined}
      className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary">
      <div className="flex items-center gap-2 px-2 py-1.5">
        {onToggleSelect && (
          <button type="button" onClick={() => onToggleSelect(group.rows)} aria-pressed={allSelected}
            data-hint={t('queueCard.batch.select')} aria-label={t('queueCard.batch.select')} className="flex shrink-0 items-center text-bambu-gray hover:text-white">
            <SelectionBox checked={allSelected} className={`h-4 w-4 ${someSelected ? 'border-bambu-green' : ''}`} />
          </button>
        )}
        {drag && (
          <button type="button" {...drag.attributes} {...drag.listeners}
            className="flex shrink-0 cursor-grab touch-none items-center text-bambu-gray/60 hover:text-white active:cursor-grabbing"
            data-hint={t('queueCard.actions.drag')} aria-label={t('queueCard.actions.drag')}>
            <GripVertical className="h-4 w-4" />
          </button>
        )}
        <button type="button" onClick={onToggleExpanded} className="flex shrink-0 items-center text-bambu-gray hover:text-white"
          data-hint={expanded ? t('queueCard.batch.collapse') : t('queueCard.batch.expand')} aria-label={expanded ? t('queueCard.batch.collapse') : t('queueCard.batch.expand')} aria-expanded={expanded}>
          {expanded ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <RowThumb row={head} />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <button type="button" onClick={onToggleExpanded} className="truncate text-left text-sm font-semibold text-white hover:underline" data-hint={rowName(head.item)}>
              {t('queueNew.copies', { name, count })}
            </button>
            <BatchTag label={t('queueNew.items', { count })} color={group.accent} />
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
            {auto ? (
              <span className="inline-flex items-center gap-1 text-bambu-gray-light">
                <Sparkles className="h-3 w-3 text-bambu-green" />
                {t('queueNew.autoTarget', { model: (head.item as AutoQueueItem).target_model || t('autoQueue.anyModel') })}
              </span>
            ) : showLane && printerHead && (
              <PrinterLaneLink printerId={printerHead.queue?.printer_id ?? printerHead.item.printer_id}
                name={printerHead.queue?.printer_name ?? printerHead.item.printer_name ?? `#${printerHead.item.queue_id}`} />
            )}
            <span className="inline-flex items-center gap-1" data-hint={t(seconds != null ? 'queueNew.sumHint' : 'queueNew.sumUnknown')}>
              <Timer className="h-3 w-3" />
              {seconds != null ? formatDuration(seconds, t) : '—'}
            </span>
            {grams != null && (
              <span className="inline-flex items-center gap-1">
                <Weight className="h-3 w-3" />
                {t('queueNew.grams', { grams: Math.round(grams) })}
              </span>
            )}
            {waiting > 0 && <span className="text-amber-700 dark:text-amber-400">{t('queueNew.waiting', { count: waiting })}</span>}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          {auto ? (
            <>
              {canAssign && (
                <button type="button" disabled={actions.busy} onClick={() => actions.autoAssign.mutate(head.item as AutoQueueItem)}
                  className="rounded p-1.5 text-bambu-green hover:bg-bambu-green/10 disabled:opacity-40"
                  data-hint={t((head.item as AutoQueueItem).status === 'failed' ? 'autoQueue.retry' : 'autoQueue.assignNow')} aria-label={t((head.item as AutoQueueItem).status === 'failed' ? 'autoQueue.retry' : 'autoQueue.assignNow')}>
                  <Zap className="h-4 w-4" />
                </button>
              )}
              {canUpdate && head.item.project_line_id != null && (
                <button type="button" disabled={actions.busy} onClick={() => actions.autoRebalance.mutate(group.rows.map((row) => row.item.id))}
                  className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40"
                  data-hint={t('autoQueue.rebalance.action')} aria-label={t('autoQueue.rebalance.action')}>
                  <Shuffle className="h-4 w-4" />
                </button>
              )}
              {canUpdate && (head.item as AutoQueueItem).status !== 'failed' && (
                <button type="button" onClick={() => onEditAutoGroup(head.item as AutoQueueItem)}
                  className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white" data-hint={t('common.edit')} aria-label={t('common.edit')}>
                  <Pencil className="h-4 w-4" />
                </button>
              )}
              {canDelete && (
                <button type="button" disabled={actions.busy} onClick={() => setConfirmCancel(true)}
                  className="rounded px-2 py-1 text-xs text-red-700 hover:bg-red-500/10 disabled:opacity-40 dark:text-red-400">
                  {t('queueNew.cancelSeries')}
                </button>
              )}
            </>
          ) : (
            <>
              {canCreate && queueId != null && (
                <button type="button" disabled={actions.busy}
                  onClick={() => actions.cloneBatch.mutate({ batchId: group.batchId, queueId, keepOrder })}
                  className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40"
                  data-hint={`${t('queueCard.batch.cloneBatch')}${keepOrder ? '' : t('orderFiling.copySuffix')}`} aria-label={`${t('queueCard.batch.cloneBatch')}${keepOrder ? '' : t('orderFiling.copySuffix')}`}>
                  <Copy className="h-4 w-4" />
                </button>
              )}
              {canUpdate && queueId != null && (
                <button type="button" disabled={actions.busy} onClick={() => actions.ungroup.mutate({ batchId: group.batchId, queueId })}
                  className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40"
                  data-hint={t('queueCard.batch.ungroup')} aria-label={t('queueCard.batch.ungroup')}>
                  <Ungroup className="h-4 w-4" />
                </button>
              )}
              {canUpdate && (
                <button type="button" disabled={actions.busy} onClick={() => setConfirmCancel(true)}
                  className="rounded p-1.5 text-bambu-gray hover:bg-red-500/10 hover:text-red-500 disabled:opacity-40"
                  data-hint={t('queueCard.batch.cancelBatch')} aria-label={t('queueCard.batch.cancelBatch')}>
                  <X className="h-4 w-4" />
                </button>
              )}
            </>
          )}
        </div>
      </div>
      {expanded && (
        <div className="space-y-1 border-t border-bambu-dark-tertiary p-1.5 pl-3">
          {group.rows.map((row) => (
            <QueueRow
              key={row.key}
              row={row}
              actions={actions}
              timeFormat={timeFormat}
              showLane={false}
              nested
              accent={group.accent}
              batchTag={{ label: t('queueNew.copies', { name, count }), color: group.accent }}
              selected={isSelected(row)}
              onToggleSelect={onToggleSelect ? () => onToggleSelect([row]) : undefined}
              {...edge(row)}
              onEdit={onEdit}
            />
          ))}
        </div>
      )}
      {confirmCancel && (
        <ConfirmModal
          title={auto ? t('queueNew.cancelSeriesTitle') : t('queueCard.batch.cancelTitle')}
          message={t('queueNew.cancelGroupMessage', { name, count })}
          confirmText={auto ? t('queueNew.cancelSeries') : t('queueCard.batch.cancelAll', { count })}
          variant="danger"
          onConfirm={() => {
            setConfirmCancel(false);
            cancelAll();
          }}
          onCancel={() => setConfirmCancel(false)}
        />
      )}
    </div>
  );
}
