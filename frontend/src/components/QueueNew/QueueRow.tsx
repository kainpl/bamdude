import { useEffect, useRef, useState, type CSSProperties, type HTMLAttributes, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  Clock,
  Copy,
  ExternalLink,
  GripVertical,
  MoreVertical,
  Package,
  Pencil,
  Play,
  Printer,
  Shuffle,
  Sparkles,
  Timer,
  Weight,
  X,
  Zap,
} from 'lucide-react';
import { api } from '../../api/client';
import type { AutoQueueItem, PrintQueueItem } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useQueueRowPicture } from '../../hooks/useQueueRowPicture';
import { useAnchoredPosition } from '../../hooks/useAnchoredPosition';
import { getBedTypeInfo } from '../../utils/bedType';
import { getColorName } from '../../utils/colors';
import { displayHex } from '../../utils/displayHex';
import { formatDateTime, formatDuration, type TimeFormat } from '../../utils/date';
import { batchName, clockTime, rowName } from './format';
import { JobLabel } from './JobLabel';
import { keepsOrderOnCopy } from '../../utils/workshopRights';
import { AutoEjectBadge } from '../AutoEjectBadge';
import { AutoQueueReturnInfo } from '../AutoQueueReturnInfo';
import { ModelCompatChip } from '../ModelCompatChip';
import { MoveToAutoButton } from '../MoveToAutoButton';
import { QueuedImg } from '../QueuedImg';
import { ThumbnailHoverPreview } from '../ThumbnailHoverPreview';
import { QueueSourceIndicator } from '../QueueSourceIndicator';
import { QueueWaitReason } from '../QueueWaitReason';
import { SelectionBox } from '../SelectionBox';
import { OnPreviousVersionMark } from '../library/VersionLagBadge';
import { AUTO_ACCENT, FAILED_ACCENT, batchAccent, type AutoRow, type PrinterRow, type Row } from './model';
import type { QueueActions } from './useQueueActions';
import { PrinterLaneLink } from './PrinterLaneLink';

export interface DragHandle {
  attributes: HTMLAttributes<HTMLElement>;
  listeners: Record<string, unknown> | undefined;
}

type Picture = { archive_id: number | null; archive_thumbnail?: string | null; library_file_id: number | null; library_file_thumbnail?: string | null };

function originalPicture(item: Picture): string | null {
  return item.archive_id != null && item.archive_thumbnail
    ? api.getArchiveThumbnail(item.archive_id)
    : item.library_file_id != null && item.library_file_thumbnail
      ? api.getLibraryFileThumbnailUrl(item.library_file_id)
      : null;
}

function Thumb({ src }: { src: string | null }) {
  const [failed, setFailed] = useState(false);
  return (
    <ThumbnailHoverPreview src={src && !failed ? src : null}
      className="h-11 w-11 shrink-0 overflow-hidden rounded-md border border-bambu-dark-tertiary bg-bambu-dark flex items-center justify-center">
      {src && !failed ? (
        <QueuedImg src={src} alt="" className="h-full w-full object-contain" onError={() => setFailed(true)} />
      ) : (
        <Package className="h-5 w-5 text-bambu-gray/60" aria-hidden />
      )}
    </ThumbnailHoverPreview>
  );
}

function PrinterThumb({ item }: { item: PrintQueueItem }) {
  const picture = useQueueRowPicture(item.source_thumbnail ? item.id : null, originalPicture(item));
  return <Thumb src={picture} />;
}

/** A row's picture, as its own row shows it: a group of copies shows its first copy's. */
export function RowThumb({ row }: { row: Row }) {
  return row.kind === 'printer' ? <PrinterThumb item={row.item} /> : <Thumb src={originalPicture(row.item)} />;
}

function Meta({ icon, children, className = '', title }: { icon?: ReactNode; children: ReactNode; className?: string; title?: string }) {
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap ${className}`} data-hint={title}>
      {icon}
      {children}
    </span>
  );
}

function StatusPill({ kind }: { kind: 'queued' | 'held' | 'failed' }) {
  const { t } = useTranslation();
  const style = {
    queued: 'bg-purple-400/15 text-purple-700 dark:text-purple-300',
    held: 'bg-amber-400/15 text-amber-700 dark:text-amber-300',
    failed: 'bg-red-500/15 text-red-700 dark:text-red-400',
  }[kind];
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${style}`}>{t(`queueNew.status.${kind}`)}</span>;
}

function IconButton({ title, onClick, disabled, children, tone = 'default' }: {
  title: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
  tone?: 'default' | 'green' | 'danger';
}) {
  const color = tone === 'green'
    ? 'text-bambu-green hover:bg-bambu-green/10'
    : tone === 'danger'
      ? 'text-bambu-gray hover:text-red-500 hover:bg-red-500/10'
      : 'text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary';
  return (
    <button type="button" onClick={onClick} disabled={disabled} data-hint={title} aria-label={title}
      className={`rounded p-1.5 disabled:opacity-40 ${color}`}>
      {children}
    </button>
  );
}

export function FileLink({ item }: { item: PrintQueueItem | AutoQueueItem }) {
  const { t } = useTranslation();
  const to = item.library_file_id != null
    ? `/files?selected=${item.library_file_id}`
    : item.archive_id != null ? `/archives?highlight=${item.archive_id}` : null;
  if (!to) return null;
  return (
    <Link to={to} data-hint={t('queueNew.openFile')} aria-label={t('queueNew.openFile')}
      className="shrink-0 text-bambu-gray hover:text-white">
      <ExternalLink className="h-3.5 w-3.5" />
    </Link>
  );
}

interface RowFrameProps {
  accent: string | null;
  nested: boolean;
  selected: boolean;
  onToggleSelect?: () => void;
  drag?: DragHandle;
  frameRef?: (node: HTMLElement | null) => void;
  style?: CSSProperties;
  tone?: 'failed';
  /** The row's own address — an AutoQueue job's ``auto-job-N``, what a «returned to the AutoQueue» link points at. */
  anchor?: string;
  children: ReactNode;
}

function RowFrame({ accent, nested, selected, onToggleSelect, drag, frameRef, style, tone, anchor, children }: RowFrameProps) {
  const { t } = useTranslation();
  const bg = tone === 'failed' ? 'bg-red-500/5 border-red-500/40' : nested ? 'bg-bambu-dark border-bambu-dark-tertiary' : 'bg-bambu-dark-secondary border-bambu-dark-tertiary';
  return (
    <div
      ref={frameRef}
      id={anchor}
      style={{ ...style, ...(accent ? { borderLeft: `3px solid ${accent}` } : {}) }}
      className={`flex items-center gap-2 rounded-lg border px-2 py-1.5 ${bg} ${selected ? 'ring-1 ring-bambu-green/60' : ''}`}
    >
      {onToggleSelect && (
        <button type="button" onClick={onToggleSelect} aria-pressed={selected} data-hint={t('queueCard.batch.select')} aria-label={t('queueCard.batch.select')}
          className="flex shrink-0 items-center text-bambu-gray hover:text-white">
          <SelectionBox checked={selected} className="h-4 w-4" />
        </button>
      )}
      {drag && (
        <button type="button" {...drag.attributes} {...drag.listeners}
          className="flex shrink-0 cursor-grab touch-none items-center text-bambu-gray/60 hover:text-white active:cursor-grabbing"
          data-hint={t('queueCard.actions.drag')} aria-label={t('queueCard.actions.drag')}>
          <GripVertical className="h-4 w-4" />
        </button>
      )}
      {children}
    </div>
  );
}

export interface QueueRowProps {
  row: Row;
  actions: QueueActions;
  timeFormat: TimeFormat;
  /** List view names the printer on every row; a printer's own section does not. */
  showLane: boolean;
  nested?: boolean;
  accent?: string | null;
  /** The group's tag on a copy inside an expanded group: its name, in its colour. */
  batchTag?: { label: string; color: string };
  selected: boolean;
  onToggleSelect?: () => void;
  drag?: DragHandle;
  frameRef?: (node: HTMLElement | null) => void;
  style?: CSSProperties;
  isFirst: boolean;
  isLast: boolean;
  onEdit: (row: Row) => void;
}

/** A row's stripe: the AutoQueue's green, red when it failed, otherwise its batch's (or its file's) hue. */
function rowAccent(row: Row): string {
  if (row.kind === 'auto') return row.item.status === 'failed' ? FAILED_ACCENT : AUTO_ACCENT;
  const { item } = row;
  return batchAccent(item.batch_id ?? `file:${item.library_file_id ?? `a${item.archive_id ?? item.id}`}`);
}

export function BatchTag({ label, color }: { label: string; color: string }) {
  return (
    <span className="shrink-0 truncate rounded border px-1.5 py-0.5 text-[10px] font-medium"
      style={{ color, backgroundColor: `${color}1f`, borderColor: `${color}55` }}>
      {label}
    </span>
  );
}

export function QueueRow(props: QueueRowProps) {
  return props.row.kind === 'printer'
    ? <PrinterQueueRow {...props} row={props.row} />
    : <AutoQueueRow {...props} row={props.row} />;
}

/** The tag of a copy shown as its own row (batches not grouped): its batch's name and copies, in its colour. */
function useCopiesTag(row: Row, accent: string | null | undefined): { label: string; color: string } | undefined {
  const { t } = useTranslation();
  if (!row.copies) return undefined;
  return { label: t('queueNew.copies', { name: batchName(row.item), count: row.copies }), color: accent ?? rowAccent(row) };
}

function PrinterQueueRow({ row, actions, timeFormat, showLane, nested = false, accent, batchTag: groupTag, selected, onToggleSelect, drag, frameRef, style, isFirst, isLast, onEdit }: QueueRowProps & { row: PrinterRow }) {
  const { t } = useTranslation();
  const copiesTag = useCopiesTag(row, accent);
  const batchTag = groupTag ?? copiesTag;
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const { item, queue, status } = row;
  const canUpdate = hasPermission('queue:update_all');
  const canCreate = hasPermission('queue:create');
  const orderOpen = (item.project_status ?? 'active') === 'active';
  const keepOrder = keepsOrderOnCopy(item.project_id, hasPermission, orderOpen);
  const bed = getBedTypeInfo(item.bed_type);
  // Every colour the row's plate prints with: the server lists them comma-separated.
  const colors = [...new Set((item.filament_color ?? '').split(',').map((part) => displayHex(part.trim())).filter(Boolean))];
  // Material and colour name together, «PLA · Bone White», so the row says what to load (#3742).
  const filaments = (item.filaments ?? []).map((filament) => {
    const hex = displayHex(filament.color);
    const type = (filament.type ?? '').trim();
    return { hex, label: [type, hex ? getColorName(hex, type) : ''].filter(Boolean).join(' · ') };
  }).filter((filament) => filament.label);
  const scheduled = item.scheduled_time ? Date.parse(item.scheduled_time) : NaN;
  const pill: 'queued' | 'held' = row.held || row.blocked ? 'held' : 'queued';

  const menu: MenuEntry[] = [
    ...(!isFirst ? [
      { label: t('queueCard.actions.moveUp'), run: () => actions.move.mutate({ id: item.id, direction: 'up' }), allowed: canUpdate },
      { label: t('queueCard.actions.bumpTop'), run: () => actions.bump.mutate(item.id), allowed: canUpdate },
    ] : []),
    ...(!isLast ? [
      { label: t('queueCard.actions.moveDown'), run: () => actions.move.mutate({ id: item.id, direction: 'down' }), allowed: canUpdate },
      { label: t('queueCard.actions.bumpBottom'), run: () => actions.bumpBottom.mutate(item.id), allowed: canUpdate },
    ] : []),
    ...(item.archive_id ? [{ label: t('queueCard.actions.viewArchive'), run: () => navigate(`/archives?highlight=${item.archive_id}`), allowed: true }] : []),
    { divider: true as const },
    { label: t('queueCard.actions.skip'), run: () => actions.skip.mutate(item.id), allowed: canUpdate },
    {
      label: item.manual_start ? t('queueCard.actions.unsetManualStart') : t('queueCard.actions.setManualStart'),
      run: () => actions.toggleManualStart.mutate(item.id),
      allowed: canUpdate,
    },
  ];

  return (
    <RowFrame accent={accent ?? rowAccent(row)} nested={nested} selected={selected} onToggleSelect={onToggleSelect} drag={drag} frameRef={frameRef} style={style}>
      <PrinterThumb item={item} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-white" data-hint={rowName(item)}>{rowName(item)}</span>
          <FileLink item={item} />
          <JobLabel label={item.label} />
          {batchTag && <BatchTag {...batchTag} />}
          <ModelCompatChip fileModel={item.sliced_for_model} targetModel={status?.effective_model || queue?.printer_model} />
          <OnPreviousVersionMark item={item} />
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
          {showLane && (
            <PrinterLaneLink printerId={queue?.printer_id ?? item.printer_id}
              name={queue?.printer_name ?? item.printer_name ?? `#${item.queue_id}`} />
          )}
          {(item.print_time_seconds ?? 0) > 0 && (
            <Meta icon={<Timer className="h-3 w-3" />} title={t('queueOperator.slicerTime')}>{formatDuration(item.print_time_seconds, t)}</Meta>
          )}
          {row.endMs != null && row.startMs != null && (
            <Meta className="font-medium text-bambu-green"
              title={t('queueNew.etaHint', { start: clockTime(row.startMs, timeFormat), end: clockTime(row.endMs, timeFormat) })}>
              {t('queueNew.eta', { time: clockTime(row.endMs, timeFormat) })}
            </Meta>
          )}
          {(item.filament_used_grams ?? 0) > 0 && (
            <Meta icon={<Weight className="h-3 w-3" />}>{t('queueNew.grams', { grams: Math.round(item.filament_used_grams ?? 0) })}</Meta>
          )}
          {filaments.map(({ hex, label }) => (
            <Meta key={`${hex}|${label}`} icon={hex ? (
              <span className="h-2.5 w-2.5 rounded-full border border-bambu-gray/60" style={{ backgroundColor: hex }}
                data-hint={hex} />
            ) : undefined}>
              {label}
            </Meta>
          ))}
          {filaments.length === 0 && (item.filament_type || colors.length > 0) && (
            <Meta icon={colors.length > 0 ? (
              <span className="inline-flex items-center gap-0.5">
                {colors.map((color) => (
                  <span key={color} className="h-2.5 w-2.5 rounded-full border border-bambu-gray/60"
                    style={{ backgroundColor: color }} data-hint={color} />
                ))}
              </span>
            ) : undefined}>
              {item.filament_type}
            </Meta>
          )}
          {bed && (
            <Meta icon={<img src={bed.icon} alt="" className="h-3.5 w-3.5 object-contain" />}>{bed.label}</Meta>
          )}
          {item.plate_id != null && <Meta>{t('printModal.plateNumber', { number: item.plate_id })}</Meta>}
          <QueueSourceIndicator state={item.source_storage} className="h-3 w-3" />
          {Number.isFinite(scheduled) && scheduled > Date.now() && (
            <Meta icon={<Clock className="h-3 w-3" />}>{t('queueNew.scheduled', { time: clockTime(scheduled, timeFormat) })}</Meta>
          )}
        </div>
        {(item.manual_start || item.auto_eject || item.waiting_reason || row.blocked) && (
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
            {item.manual_start && (
              <span className="rounded-full bg-purple-400/15 px-2 py-0.5 text-[11px] font-medium text-purple-700 dark:text-purple-300">
                {t('queueNew.manualStart')}
              </span>
            )}
            <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
            {row.blocked && (
              <Meta icon={<Clock className="h-3 w-3" />} className="text-amber-700 dark:text-amber-400">{t(`queueNew.blocked.${row.blocked}`)}</Meta>
            )}
            {item.waiting_reason && (
              <Meta icon={<Clock className="h-3 w-3" />} className="whitespace-normal text-purple-700 dark:text-purple-300">
                <span><QueueWaitReason item={item} printerId={queue?.printer_id} /></span>
              </Meta>
            )}
          </div>
        )}
      </div>
      <StatusPill kind={pill} />
      <div className="flex shrink-0 items-center gap-0.5">
        {canCreate && (
          <IconButton title={`${t('queueCard.actions.clone')}${keepOrder ? '' : t('orderFiling.copySuffix')}`} disabled={actions.busy}
            onClick={() => actions.clone.mutate({ id: item.id, keepOrder })}>
            <Copy className="h-4 w-4" />
          </IconButton>
        )}
        {item.waiting_reason_code === 'filament_short' && canUpdate && (
          <IconButton title={t('queueCard.printAnywayHint')} tone="green" disabled={actions.busy}
            onClick={() => actions.printAnyway.mutate(item.id)}>
            <Printer className="h-4 w-4" />
          </IconButton>
        )}
        {item.manual_start && canUpdate && (
          <IconButton title={t('queueCard.startItem')} tone="green" disabled={actions.busy} onClick={() => actions.start.mutate(item.id)}>
            <Play className="h-4 w-4" />
          </IconButton>
        )}
        <MoveToAutoButton item={item} />
        {canUpdate && (
          <IconButton title={t('queueCard.editItem')} onClick={() => onEdit(row)}>
            <Pencil className="h-4 w-4" />
          </IconButton>
        )}
        {canUpdate && (
          <IconButton title={t('queueCard.cancelItem')} tone="danger" disabled={actions.busy} onClick={() => actions.cancel.mutate(item.id)}>
            <X className="h-4 w-4" />
          </IconButton>
        )}
        <RowMenu items={menu} disabled={actions.busy} />
      </div>
    </RowFrame>
  );
}

function AutoQueueRow({ row, actions, nested = false, accent, batchTag: groupTag, selected, onToggleSelect, drag, frameRef, style, onEdit }: QueueRowProps & { row: AutoRow }) {
  const { t } = useTranslation();
  const copiesTag = useCopiesTag(row, accent);
  const batchTag = groupTag ?? copiesTag;
  const { hasPermission } = useAuth();
  const { item } = row;
  const failed = item.status === 'failed';
  const canAssign = hasPermission('queue:reorder');
  const canDelete = hasPermission('queue:delete_all');
  const canEdit = hasPermission('queue:update_all');
  const canCreate = hasPermission('queue:create');
  const keepOrder = keepsOrderOnCopy(item.project_id, hasPermission);
  const filamentTypes = [...new Set([
    ...(item.required_filament_types ?? []),
    ...(item.filament_overrides ?? []).flatMap((override) => override.type ? [override.type] : []),
  ])];
  const forcedColors = Object.entries(item.forced_filament_colors ?? {}).flatMap(([slot, color]) => {
    const hex = displayHex(color);
    return hex ? [{ slot, hex }] : [];
  });
  const scheduled = item.scheduled_time ? Date.parse(item.scheduled_time) : NaN;
  const target = item.target_model || t('autoQueue.anyModel');

  return (
    <RowFrame accent={accent ?? rowAccent(row)} nested={nested} selected={selected} onToggleSelect={onToggleSelect} drag={drag}
      frameRef={frameRef} style={style} tone={failed ? 'failed' : undefined} anchor={`auto-job-${item.id}`}>
      <Thumb src={originalPicture(item)} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-white" data-hint={rowName(item)}>{rowName(item)}</span>
          <FileLink item={item} />
          <JobLabel label={item.label} />
          {batchTag && <BatchTag {...batchTag} />}
          <OnPreviousVersionMark item={item} />
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-bambu-gray">
          <Meta icon={<Sparkles className="h-3 w-3 text-bambu-green" />} className="text-bambu-gray-light">
            {t('queueNew.autoTarget', { model: target })}
            {item.target_location?.name ? ` · ${item.target_location.name}` : ''}
          </Meta>
          {item.rebalanced_from_model && (
            <Meta className="text-bambu-green/80"
              title={t('autoQueue.rebalance.movedFrom', { model: item.rebalanced_from_model, when: formatDateTime(item.rebalanced_at) })}>
              ← {item.rebalanced_from_model}
            </Meta>
          )}
          {(item.print_time_seconds ?? 0) > 0 && (
            <Meta icon={<Timer className="h-3 w-3" />} title={t('queueOperator.slicerTime')}>{formatDuration(item.print_time_seconds, t)}</Meta>
          )}
          {filamentTypes.length > 0 && <Meta>{filamentTypes.join(', ')}</Meta>}
          {item.force_color_match && <Meta>{t('autoQueue.exactColor')}</Meta>}
          {forcedColors.map(({ slot, hex }) => (
            <Meta key={slot} icon={<span className="h-2.5 w-2.5 rounded-full border border-bambu-gray/60" style={{ backgroundColor: hex }} />}>
              {t('autoQueue.forcedSlotColor', { slot, color: hex })}
            </Meta>
          ))}
          {item.plate_id != null && <Meta>{t('printModal.plateNumber', { number: item.plate_id })}</Meta>}
          <QueueSourceIndicator state={item.source_storage} held={failed} className="h-3 w-3" />
          {Number.isFinite(scheduled) && scheduled > Date.now() && (
            <Meta icon={<Clock className="h-3 w-3" />}>{t('queueNew.scheduled', { time: clockTime(scheduled, 'system') })}</Meta>
          )}
        </div>
        {(item.manual_start || item.auto_eject || item.waiting_reason || item.failed_return_count || item.unsent_return_count) ? (
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs">
            {item.manual_start && (
              <span className="rounded-full bg-purple-400/15 px-2 py-0.5 text-[11px] font-medium text-purple-700 dark:text-purple-300">
                {t('queueNew.manualStart')}
              </span>
            )}
            <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
            <AutoQueueReturnInfo count={item.failed_return_count} reason={item.return_refusal_code}
              unsentCount={item.unsent_return_count} printer={item.unsent_return_printer} />
            {item.waiting_reason && (
              <Meta icon={<Clock className="h-3 w-3" />}
                className={`whitespace-normal ${failed ? 'text-red-700 dark:text-red-400' : 'text-purple-700 dark:text-purple-300'}`}>
                <span><QueueWaitReason item={item} /></span>
              </Meta>
            )}
          </div>
        ) : null}
      </div>
      <StatusPill kind={failed ? 'failed' : item.waiting_reason ? 'held' : 'queued'} />
      <div className="flex shrink-0 items-center gap-0.5">
        {canCreate && !failed && (
          <IconButton title={`${t('queueCard.actions.clone')}${keepOrder ? '' : t('orderFiling.copySuffix')}`} disabled={actions.busy}
            onClick={() => actions.autoClone.mutate({ id: item.id, keepOrder })}>
            <Copy className="h-4 w-4" />
          </IconButton>
        )}
        {canAssign && (
          <IconButton title={t(failed ? 'autoQueue.retry' : 'autoQueue.assignNow')} tone="green" disabled={actions.busy}
            onClick={() => actions.autoAssign.mutate(item)}>
            <Zap className="h-4 w-4" />
          </IconButton>
        )}
        {canEdit && !failed && item.project_line_id != null && (
          <IconButton title={t('autoQueue.rebalance.action')} disabled={actions.busy} onClick={() => actions.autoRebalance.mutate([item.id])}>
            <Shuffle className="h-4 w-4" />
          </IconButton>
        )}
        {canEdit && !failed && (
          <IconButton title={t('common.edit')} onClick={() => onEdit(row)}>
            <Pencil className="h-4 w-4" />
          </IconButton>
        )}
        {canDelete && (
          <IconButton title={t('common.cancel')} tone="danger" disabled={actions.busy} onClick={() => actions.autoCancel.mutate(item.id)}>
            <X className="h-4 w-4" />
          </IconButton>
        )}
      </div>
    </RowFrame>
  );
}

type MenuEntry = { label: string; run: () => void; allowed: boolean } | { divider: true };

export function RowMenu({ items, disabled }: { items: MenuEntry[]; disabled?: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const anchorRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const coords = useAnchoredPosition(anchorRef, open, undefined, panelRef);
  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [open]);
  return (
    <>
      <button ref={anchorRef} type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} disabled={disabled}
        className="rounded p-1.5 text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white disabled:opacity-40"
        data-hint={t('queueCard.actions.more')} aria-label={t('queueCard.actions.more')}>
        <MoreVertical className="h-4 w-4" />
      </button>
      {open && createPortal(
        <>
          {/* not-a-modal: menu */}
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div ref={panelRef}
            style={{ position: 'fixed', ...coords, visibility: coords ? 'visible' : 'hidden', overflowY: 'auto' }}
            className="z-[49] min-w-[190px] rounded-md border border-bambu-dark-tertiary bg-bambu-dark-secondary py-1 text-xs shadow-xl">
            {items.map((entry, index) => 'divider' in entry
              ? <div key={`d${index}`} className="my-1 border-t border-bambu-dark-tertiary" />
              : (
                <button key={entry.label} type="button" disabled={!entry.allowed}
                  onClick={() => { setOpen(false); entry.run(); }}
                  className="w-full px-2 py-1.5 text-left text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent">
                  {entry.label}
                </button>
              ))}
          </div>
        </>,
        document.body,
      )}
    </>
  );
}
