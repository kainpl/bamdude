import { QueueWaitReason } from './QueueWaitReason';
import { AutoQueueReturnInfo } from './AutoQueueReturnInfo';
import { MoveToAutoButton } from './MoveToAutoButton';
import { QueueDuration } from './QueueDuration';
import { UsageProjection } from './UsageProjection';
import { sharedSlicerTime } from '../utils/slicerTime';
import { AutoEjectBadge } from './AutoEjectBadge';
import { OnPreviousVersionMark } from './library/VersionLagBadge';
import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { createPortal } from 'react-dom';
import { useAnchoredPosition } from '../hooks/useAnchoredPosition';
import { Link, useNavigate } from 'react-router';
import { useInfiniteQuery, useQuery, useMutation, useQueryClient, useIsMutating } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  DndContext,
  closestCenter,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core';
import {
  arrayMove,
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import {
  Pause,
  Play,
  Route,
  Square,
  AlertCircle,
  Clock,
  ChevronDown,
  ChevronUp,
  ChevronRight,
  X,
  Loader2,
  CircleCheck,
  Layers,
  Ungroup,
  GripVertical,
  MoreVertical,
  Upload,
  Ban,
  RotateCcw,
  ListPlus,
  Copy,
  Trash2,
} from 'lucide-react';
import { ConfirmModal } from './ConfirmModal';
import { SelectionBox } from './SelectionBox';
import { BatchActionDialog } from './Queue/BatchActionDialog';
import { CopyQueueModal } from './CopyQueueModal';
import { copyableItems, withCurrentPrint } from '../lib/copyQueue';
import { LibraryPickerModal } from './LibraryPickerModal';
import { QueueSequencer } from './QueueSequencer';
import type { SequencedFile } from './QueueSequencer';
import { api, ApiError, withMediaToken } from '../api/client';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay, farmStatusPollInterval } from '../api/farmReadBudget';
import type { PrinterQueue, PrintQueueItem, Permission } from '../api/client';
import { Card, CardContent } from './Card';
import { useAuth } from '../contexts/AuthContext';
import { partitionDroppedFiles, dropRejectionKey } from '../utils/printableDrop';
import { isPrintable } from '../lib/fileTags';
import { useToast } from '../contexts/ToastContext';
import { formatETA, formatDuration } from '../utils/date';
import { getBedTypeInfo } from '../utils/bedType';
import { mapModelCode } from '../utils/printer';
import { modelCompatibility } from '../utils/modelCompatibility';
import { ModelCompatChip } from './ModelCompatChip';
import { queueResumePayload } from '../utils/queueStatus';
import { invalidateQueueViews } from '../utils/queryInvalidation';
import { usePlateDefects } from '../hooks/usePlateDefects';
import { keepsOrderOnCopy } from '../utils/workshopRights';
import { failureText, isStaleClaim } from '../utils/failureText';
import { PlateDefectsRow } from './PlateDefectsRow';
import { QueueSourceIndicator } from './QueueSourceIndicator';
import { usePrinterQueueRows, useQueueSummarySnapshot } from '../hooks/FarmQueueScope';
import { QueuedImg } from './QueuedImg';

interface QueueCardProps {
  queue: PrinterQueue;
  onEditItem?: (item: PrintQueueItem) => void;
  /** WindowVirtualGrid must measure a full card; normal grids can defer it. */
  virtualized?: boolean;
}

// 6 distinct hues for batch grouping — intentionally avoids green (success)
// and red (error) so the stripe can't be confused with status colors.
// Border color goes inline via `style` (Tailwind JIT can miss dynamic class
// suffixes); badge classes stay as full literals so the tint is JIT-safe.
const BATCH_PALETTE: { color: string; badge: string }[] = [
  { color: '#60a5fa', badge: 'bg-blue-100 dark:bg-blue-400/20 text-blue-700 dark:text-blue-400' },
  { color: '#c084fc', badge: 'bg-purple-400/20 text-purple-700 dark:text-purple-400' },
  { color: '#fbbf24', badge: 'bg-amber-400/20 text-amber-700 dark:text-amber-400' },
  { color: '#2dd4bf', badge: 'bg-teal-400/20 text-teal-700 dark:text-teal-400' },
  { color: '#f472b6', badge: 'bg-pink-400/20 text-pink-400' },
  { color: '#22d3ee', badge: 'bg-cyan-400/20 text-cyan-700 dark:text-cyan-400' },
];

function getBatchAccent(batchId: string): (typeof BATCH_PALETTE)[number] {
  // djb2 hash — deterministic, spreads short strings well enough for 6 buckets.
  let h = 5381;
  for (let i = 0; i < batchId.length; i++) {
    h = ((h << 5) + h + batchId.charCodeAt(i)) | 0;
  }
  return BATCH_PALETTE[Math.abs(h) % BATCH_PALETTE.length];
}

const STATUS_BORDER: Record<string, string> = {
  idle: 'border-bambu-green/30',
  printing: 'border-blue-400/30',
  paused: 'border-yellow-400/30',
  error: 'border-red-400/30',
};

const STATUS_BADGE: Record<string, { bg: string; text: string }> = {
  idle: { bg: 'bg-bambu-green/20', text: 'text-bambu-green' },
  printing: { bg: 'bg-blue-400/20', text: 'text-blue-700 dark:text-blue-400' },
  paused: { bg: 'bg-yellow-400/20', text: 'text-yellow-700 dark:text-yellow-400' },
  error: { bg: 'bg-red-400/20', text: 'text-red-700 dark:text-red-400' },
};

export function StatusBadge({ status, t }: { status: string; t: (key: string) => string }) {
  const style = STATUS_BADGE[status] ?? STATUS_BADGE.idle;
  return (
    <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${style.bg} ${style.text}`}>
      {t(`queueCard.status.${status}`)}
    </span>
  );
}

export function QueueCard({ queue, onEditItem, virtualized = false }: QueueCardProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission, canModify } = useAuth();
  const [expanded, setExpanded] = useState(false);

  // Drag-drop: drop a sliced file on the queue card → upload to library +
  // open PrintModal locked to this printer in 'specific' (add-to-queue)
  // mode. Mirrors the printer-card direct-print flow but lands the job in
  // the queue instead of starting it immediately, and ignores printer
  // status (idle/printing/paused) — adding to a queue is always allowed.
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [isDropUploading, setIsDropUploading] = useState(false);
  // Files just dropped on this card, waiting to go through the Schedule dialog
  // one at a time. Same run the library's bulk Schedule uses.
  const [droppedForQueue, setDroppedForQueue] = useState<SequencedFile[] | null>(null);
  // The same batch, chosen instead of dropped. Both end in `droppedForQueue`
  // and the same per-file Schedule dialog — only the way in differs.
  const [pickerOpen, setPickerOpen] = useState(false);
  // Copying this queue onto other printers of the same model. Lands in the same
  // `droppedForQueue` run as everything else, with every chosen printer pinned.
  const [copyOpen, setCopyOpen] = useState(false);
  const [copyTargetIds, setCopyTargetIds] = useState<number[] | null>(null);
  const dragCounterRef = useRef(0);

  // Pull system time-format so ETA respects the user's 12h/24h choice.
  // Cached globally — shared with everywhere else that reads settings.
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 60_000,
  });
  const timeFormat = (settings?.time_format ?? 'system') as 'system' | '12h' | '24h';

  // The queue page owns farm-wide active rows. Standalone cards retain a
  // scoped fallback instead of fetching the whole farm for one printer.
  const { data: pendingItems } = usePrinterQueueRows(queue.printer_id, 'pending');

  const { data: queueSummary, isError: queueSummaryError, isPending: queueSummaryPending } = useQueueSummarySnapshot();
  const issueCounts = queueSummary?.groups.find(group => group.queue_id === queue.id);
  const issueCount = (issueCounts?.failed_count ?? 0) + (issueCounts?.skipped_count ?? 0) + (issueCounts?.cancelled_count ?? 0);

  // Fetch printing item (real or virtual) — used to get source badge for
  // external / direct-dispatch prints.  Virtual items have is_virtual=true.
  const { data: printingItems } = usePrinterQueueRows(queue.printer_id, 'printing');
  const currentItem = printingItems?.[0];

  // Fetch printer status
  const { data: status } = useQuery({
    queryKey: ['printerStatus', queue.printer_id],
    queryFn: ({ signal }) => api.getPrinterStatus(queue.printer_id, signal),
    refetchInterval: query => farmStatusPollInterval(5000, query),
  });
  const { data: modelMatrix } = useQuery({
    queryKey: ['modelCompatibility'], queryFn: api.getModelCompatibility, staleTime: 60 * 60 * 1000,
  });

  // Pause/Resume queue mutation
  const toggleQueueMutation = useMutation({
    mutationFn: (data: { status?: 'idle' | 'paused'; is_paused?: boolean; auto_distribute_eligible?: boolean }) =>
      api.updateQueue(queue.id, data),
    onSuccess: () => {
      invalidateQueueViews(queryClient);
      showToast(t('queueCard.toast.statusUpdated'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
    },
  });

  // Start queue item mutation
  const startItemMutation = useMutation({
    mutationFn: (itemId: number) => api.startQueueItem(itemId),
    onSuccess: () => {
      invalidateQueueViews(queryClient);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      showToast(t('queueCard.toast.itemStarted'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
    },
  });

  // Cancel queue item mutation
  const cancelItemMutation = useMutation({
    mutationFn: (itemId: number) => api.cancelQueueItem(itemId),
    onSuccess: () => {
      invalidateQueueViews(queryClient);
      showToast(t('queue.toast.cancelled'), 'success');
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
    },
  });

  // Printer-control mutations for the current-print card (works for
  // real queue items AND virtual external/direct-dispatch items).
  const pausePrintMutation = useMutation({
    mutationFn: () => api.pausePrint(queue.printer_id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      showToast(t('queueCard.toast.paused'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  const resumePrintMutation = useMutation({
    mutationFn: () => api.resumePrint(queue.printer_id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      showToast(t('queueCard.toast.resumed'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  const stopPrintMutation = useMutation({
    mutationFn: () => api.stopPrint(queue.printer_id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      invalidateQueueViews(queryClient);
      showToast(t('queueCard.toast.stopped'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  // ── Queue item commands (reorder / bump / clone / skip / toggle / retry) ──
  const invalidateQueue = () => invalidateQueueViews(queryClient);

  const reorderMutation = useMutation({
    mutationFn: ({ id, direction }: { id: number; direction: 'up' | 'down' }) =>
      api.reorderQueueItem(id, direction),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.moved'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const bumpMutation = useMutation({
    mutationFn: (id: number) => api.bumpQueueItem(id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.bumped'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const bumpBottomMutation = useMutation({
    mutationFn: (id: number) => api.bumpQueueItemBottom(id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.bumpedBottom'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const cloneMutation = useMutation({
    mutationFn: ({ id, scope, keepOrder }: { id: number; scope: 'single' | 'batch'; keepOrder: boolean }) =>
      api.cloneQueueItem(id, scope, keepOrder),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.cloned'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const skipMutation = useMutation({
    mutationFn: (id: number) => api.skipQueueItem(id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.skipped'), 'success');
    },
    onError: (err: Error) => {
      // 409 is the skip's compare-and-set losing (`recovery_changed`): the row stopped being
      // pending — most often the scheduler started it — and nothing was skipped. The detail is a
      // bare code, so the sentence is ours; the list is refreshed to show what the row is now.
      if (err instanceof ApiError && err.status === 409) {
        invalidateQueue();
        showToast(t('queueCard.toast.skipChanged'), 'error');
        return;
      }
      showToast(err.message, 'error');
    },
  });

  const toggleManualStartMutation = useMutation({
    mutationFn: (id: number) => api.toggleManualStart(id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.manualStartToggled'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  // A batch action names THIS card's queue: the copies of one AutoQueue batch can sit on several
  // printers, and the operator acts on the ones in front of them (G03 D1). A 409
  // `batch_spans_queues` would arrive with its own translated sentence, toasted below.
  const cancelBatchMutation = useMutation({
    mutationFn: (batchId: string) => api.cancelBatch(batchId, queue.id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.batchCancelled'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const cloneBatchMutation = useMutation({
    mutationFn: ({ batchId, keepOrder }: { batchId: string; keepOrder: boolean }) =>
      api.cloneBatch(batchId, queue.id, 'batch', keepOrder),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.toast.batchCloned'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  // --- Multi-select + batch grouping + collapse (upstream #1743) ---------------
  // Selection is scoped to this printer's card — a batch is per-queue, so a
  // selection can't span cards. Group/Ungroup ride on our existing batch_id.
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const toggleSelect = (id: number) =>
    setSelectedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const clearSelection = () => setSelectedIds(new Set());

  // Per-batch collapse, persisted in localStorage (batch_ids are globally-unique
  // UUIDs, so one shared key across all cards is safe).
  const [collapsedBatches, setCollapsedBatches] = useState<Set<string>>(() => {
    try {
      const raw = localStorage.getItem('queueCollapsedBatches');
      return raw ? new Set<string>(JSON.parse(raw)) : new Set();
    } catch {
      return new Set();
    }
  });
  const toggleBatchCollapse = (batchId: string) =>
    setCollapsedBatches(prev => {
      const next = new Set(prev);
      if (next.has(batchId)) next.delete(batchId);
      else next.add(batchId);
      try {
        localStorage.setItem('queueCollapsedBatches', JSON.stringify([...next]));
      } catch {
        /* localStorage unavailable — collapse just won't persist */
      }
      return next;
    });

  const groupMutation = useMutation({
    mutationFn: (itemIds: number[]) => api.groupItemsIntoBatch(itemIds),
    onSuccess: () => {
      invalidateQueue();
      clearSelection();
      showToast(t('queueCard.batch.grouped'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const ungroupMutation = useMutation({
    mutationFn: (batchId: string) => api.ungroupBatch(batchId, queue.id),
    onSuccess: () => {
      invalidateQueue();
      showToast(t('queueCard.batch.ungrouped'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  // Drag-reorder (upstream #1743). Bulk-renumbers the whole pending list via
  // /queue/reorder. Enabled only in the clean expanded state with no collapsed
  // batch on this card, so a drag can never move a hidden row or split a batch;
  // the up/down/bump buttons stay as the always-available fallback.
  const dndSensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }));
  const reorderQueueMutation = useMutation({
    mutationFn: (items: { id: number; position: number }[]) => api.reorderQueue(items),
    onSuccess: () => invalidateQueue(),
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  const borderClass = STATUS_BORDER[queue.status] ?? STATUS_BORDER.idle;
  const pending = pendingItems ?? [];
  const pendingCount = pending.length;
  const hasCollapsedBatchHere = pending.some(p => p.batch_id && collapsedBatches.has(p.batch_id));
  const dragEnabled = expanded && !hasCollapsedBatchHere && hasPermission('queue:update_all');

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (!dragEnabled || !over || active.id === over.id) return;
    const oldIndex = pending.findIndex(p => p.id === active.id);
    const newIndex = pending.findIndex(p => p.id === over.id);
    if (oldIndex < 0 || newIndex < 0) return;
    const reordered = arrayMove(pending, oldIndex, newIndex);
    reorderQueueMutation.mutate(reordered.map((it, idx) => ({ id: it.id, position: idx + 1 })));
  };

  const canDrop = hasPermission('queue:create');

  const handleCardDragEnter = (e: DragEvent<HTMLDivElement>) => {
    if (!canDrop) return;
    if (!e.dataTransfer.types.includes('Files')) return;
    e.preventDefault();
    dragCounterRef.current += 1;
    if (dragCounterRef.current === 1) setIsDraggingFile(true);
  };
  const handleCardDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!canDrop) return;
    if (!e.dataTransfer.types.includes('Files')) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  };
  const handleCardDragLeave = (e: DragEvent<HTMLDivElement>) => {
    if (!canDrop) return;
    e.preventDefault();
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1);
    if (dragCounterRef.current === 0) setIsDraggingFile(false);
  };
  const handleCardDrop = async (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    dragCounterRef.current = 0;
    setIsDraggingFile(false);
    if (!canDrop) return;

    // ⚠️ Every dropped file is answered for — the unwanted ones by name, right
    // here; the rest by going through the Schedule dialog one at a time.
    const { candidates, rejected } = partitionDroppedFiles(Array.from(e.dataTransfer.files));
    for (const { file: bad, rejection } of rejected) {
      showToast(t(dropRejectionKey(rejection), { filename: bad.name }), 'error');
    }
    if (candidates.length === 0) return;

    setIsDropUploading(true);
    try {
      // ⚠️ Every candidate, not just the first. Each goes through the same
      // deduplication as any upload, so re-dropping a file the library already
      // has reuses that row instead of making a second one.
      const queued: { id: number; name: string }[] = [];
      for (const candidate of candidates) {
        try {
          const result = await api.uploadLibraryFile(candidate, null);
          if (result.outcome !== 'created') {
            showToast(t('fileManager.dedupUsedExisting', { name: result.filename }), 'info');
          }
          if (!isPrintable(result)) {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.dropNoGcodeInside', { filename: candidate.name }), 'error');
            continue;
          }
          // ⚠️ No recorded model means nothing can be verified — not the
          // target for the auto-queue, not the match against the printer this
          // was dropped on. Refused here, before the dialog, rather than
          // queued on a guess: the item would otherwise wait for a machine
          // nobody chose, or print on the wrong one.
          const slicedFor = (result.metadata as Record<string, unknown>)?.sliced_for_model as string | undefined;
          if (!slicedFor) {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.dropNoSlicedForModel', { filename: candidate.name }), 'error');
            continue;
          }
          if (modelCompatibility(slicedFor, status?.effective_model || queue.printer_model, modelMatrix?.models) === 'incompatible') {
            if (result.outcome === 'created') await api.deleteLibraryFile(result.id).catch(() => {});
            showToast(t('printers.incompatibleFile', { slicedFor, printerModel: mapModelCode(queue.printer_model) }), 'error');
            continue;
          }
          queued.push({ id: result.id, name: result.filename });
        } catch {
          showToast(t('common.uploadFailed'), 'error');
        }
      }
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      if (queued.length > 0) setDroppedForQueue(queued);
    } finally {
      setIsDropUploading(false);
    }
  };


  const dropOverlay = (isDraggingFile || isDropUploading) ? (
    <div className="absolute inset-0 z-30 pointer-events-none flex items-center justify-center rounded-xl border-2 border-dashed border-bambu-green bg-bambu-green/10 backdrop-blur-sm">
      <div className="flex flex-col items-center gap-2 text-center px-4">
        {isDropUploading ? (
          <>
            <Loader2 className="w-8 h-8 text-bambu-green animate-spin" />
            <p className="text-sm font-medium text-white">{t('common.uploading')}</p>
          </>
        ) : (
          <>
            <Upload className="w-8 h-8 text-bambu-green" />
            <p className="text-sm font-medium text-white">{t('queueCard.dropToQueue')}</p>
            <p className="text-xs text-bambu-green">{t('queueCard.dropToQueueHint')}</p>
          </>
        )}
      </div>
    </div>
  ) : null;

  // What a copy would take: the running print first, then the queue in order —
  // what "the queue right now" means to somebody looking at the card.
  //
  // ⚠️ The running print is added from the printer's live status when the queue
  // has no row for it. A print started from the screen or the slicer usually
  // has none, and the card shows it anyway because its "currently printing"
  // block reads MQTT — so a copy that only read queue rows had no button on
  // exactly the machine a farm most wants to clone.
  const queueRows = useMemo(
    () => [...(printingItems ?? []), ...(pendingItems ?? [])],
    [printingItems, pendingItems],
  );
  const copySourceItems = useMemo(
    () => withCurrentPrint(copyableItems(queueRows), status),
    [queueRows, status],
  );
  const canCopyQueue = copySourceItems.length > 0;

  const copyQueueModal = copyOpen ? (
    <CopyQueueModal
      source={queue}
      items={copySourceItems}
      onCancel={() => setCopyOpen(false)}
      onConfirm={(files, printerIds) => {
        setCopyOpen(false);
        setCopyTargetIds(printerIds);
        setDroppedForQueue(files);
      }}
    />
  ) : null;

  const libraryPicker = pickerOpen ? (
    <LibraryPickerModal
      printerModel={status?.effective_model || queue.printer_model}
      targetName={queue.printer_name ?? `Printer #${queue.printer_id}`}
      onCancel={() => setPickerOpen(false)}
      onConfirm={(files) => {
        setPickerOpen(false);
        setDroppedForQueue(files);
      }}
    />
  ) : null;

  const dropPrintModal = droppedForQueue ? (
    <QueueSequencer
      files={droppedForQueue}
      // The card IS the printer, so the run is pinned to it — shown in the
      // dialog and not untickable, rather than hidden. A copy run pins the
      // printers it was aimed at instead; PrintModal queues to every one of
      // them and maps filament per printer, so one dialog covers a whole GROUP
      // of items across every target printer. (Once per item until copies
      // learned to group — the plate still rides on each item, so nothing is
      // expanded.)
      initialSelectedPrinterIds={copyTargetIds ?? [queue.printer_id]}
      lockPrinterSelection
      lockDispatchMode
      onDone={() => {
        setDroppedForQueue(null);
        setCopyTargetIds(null);
        invalidateQueueViews(queryClient);
      }}
    />
  ) : null;

  // --- Card view ---

  const hasAutoDispatchItems = pendingItems?.some(item => !item.manual_start) ?? false;
  const needsClearPlate =
    (status?.state === 'FINISH' || status?.state === 'FAILED') &&
    !!status?.awaiting_plate_clear &&
    hasAutoDispatchItems;

  // The defects counters beside this pair — the same hook the printer card and
  // its queue widget use, so the Queue page is not the one place without them.
  // Declared after `needsClearPlate` because the query is gated on it.
  const queueDefects = usePlateDefects(queue.printer_id, needsClearPlate);

  // The other answer to a full plate — see services/plate_hold on the backend.
  const repeatPrintMutation = useMutation({
    mutationFn: () => api.repeatPrint(queue.printer_id, queueDefects.repeatBody()),
    onSuccess: (result) => {
      invalidateQueueViews(queryClient);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      showToast(t('queue.repeatPrintSuccess'), 'success');
      queueDefects.afterAnswer(result.ledger_refused_parts);
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
      queueDefects.afterFailedAnswer();
    },
  });

  const clearPlateMutation = useMutation({
    mutationFn: () => api.clearPlate(queue.printer_id, queueDefects.body()),
    onSuccess: (result) => {
      invalidateQueueViews(queryClient);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', queue.printer_id] });
      showToast(t('queue.clearPlateSuccess'), 'success');
      queueDefects.afterAnswer(result.ledger_refused_parts);
    },
    onError: (err: Error) => {
      showToast(err.message, 'error');
      queueDefects.afterFailedAnswer();
    },
  });

  // Find the current printing item (first printing-status item from pending query, or use status info)
  const currentPrintName = status?.subtask_name || status?.current_print;
  const currentThumbnail = status?.cover_url;

  // A queue is "halted" (dispatching nothing) for two distinct reasons:
  // the operator paused it (is_paused), or it auto-paused / faulted
  // (status paused/error). The single Pause/Resume control surfaces both.
  const queueHalted = queue.is_paused || queue.status === 'paused' || queue.status === 'error';

  const handlePauseResume = () => {
    if (!hasPermission('queue:update_all')) return;
    if (queueHalted) {
      // Resume: clear the operator pause AND any status-level paused/error
      // state, so this single control fully restarts dispatch.
      toggleQueueMutation.mutate(queueResumePayload(queue.status));
    } else {
      // Pause — allowed in any status, including while printing.
      toggleQueueMutation.mutate({ is_paused: true });
    }
  };

  const visibleItems = expanded ? pending : pending.slice(0, 2);
  const hiddenCount = pendingCount - 2;

  // A collapsed batch is represented by its first pending sibling only; the rest
  // are hidden until expanded. isBatchFirst keys off the pending order.
  const isBatchFirst = (it: PrintQueueItem) =>
    !!it.batch_id && pending.find(p => p.batch_id === it.batch_id)?.id === it.id;
  const renderedItems = visibleItems.filter(
    it => !(it.batch_id && collapsedBatches.has(it.batch_id)) || isBatchFirst(it),
  );

  return (
    <div
      className="relative"
      data-live-status-printer-id={queue.printer_id}
      style={virtualized ? undefined : { contentVisibility: 'auto', containIntrinsicSize: '480px' }}
      onDragEnter={handleCardDragEnter}
      onDragOver={handleCardDragOver}
      onDragLeave={handleCardDragLeave}
      onDrop={handleCardDrop}
    >
    <Card className={`${borderClass} border`}>
      <CardContent className="!p-4 space-y-3">
        {/* Header */}
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-bold truncate">
            <Link
              to={`/#printer-${queue.printer_id}`}
              className="text-white hover:text-bambu-green transition-colors"
              title={t('queueCard.goToPrinter')}
            >
              {queue.printer_name ?? `Printer #${queue.printer_id}`}
            </Link>
          </h3>
          <div className="flex items-center gap-2 flex-shrink-0">
            <StatusBadge status={queue.status} t={t} />
            {queue.is_paused && (
              <span className="px-1.5 py-0.5 rounded text-[10px] leading-tight bg-yellow-400/20 text-yellow-700 dark:text-yellow-400 flex items-center gap-1">
                <Pause className="w-2.5 h-2.5" />
                {t('queueCard.pausedPill')}
              </span>
            )}
            {!queue.auto_distribute_eligible && (
              <span className="px-1.5 py-0.5 rounded text-[10px] leading-tight bg-orange-400/20 text-orange-700 dark:text-orange-400 flex items-center gap-1">
                <Route className="w-2.5 h-2.5" />
                {t('queueCard.autoDistributeOffPill')}
              </span>
            )}
            {/* Only when there is a queue to copy — a running print or something
                waiting. An empty queue copies nothing, and a button that opens
                a dialog to say so is worse than one that is not there. */}
            {canDrop && canCopyQueue && (
              <button
                onClick={() => setCopyOpen(true)}
                className="p-1 rounded hover:bg-bambu-dark-tertiary transition-colors"
                title={t('copyQueue.open')}
              >
                <Copy className="w-4 h-4 text-bambu-gray" />
              </button>
            )}
            {/* Same permission as the drop zone this sits beside — both add
                items to this queue, and only the gesture differs. */}
            {canDrop && (
              <button
                onClick={() => setPickerOpen(true)}
                className="p-1 rounded hover:bg-bambu-dark-tertiary transition-colors"
                title={t('libraryPicker.open')}
              >
                <ListPlus className="w-4 h-4 text-bambu-gray" />
              </button>
            )}
            {/* Queue pause/resume — available in every state, including
                while a print is running. Pausing leaves the running print
                alone; only the next dispatch + new-item adds are gated. */}
            {/* Auto-queue routing opt-out — orthogonal to pause: pause
                halts THIS queue's dispatch, this flag only tells the
                AutoQueue distributor to route new work elsewhere. */}
            <button
              onClick={() =>
                hasPermission('queue:update_all') &&
                toggleQueueMutation.mutate({ auto_distribute_eligible: !queue.auto_distribute_eligible })
              }
              disabled={toggleQueueMutation.isPending || !hasPermission('queue:update_all')}
              className="p-1 rounded hover:bg-bambu-dark-tertiary transition-colors disabled:opacity-50"
              title={
                queue.auto_distribute_eligible
                  ? t('queueCard.autoDistributeOn')
                  : t('queueCard.autoDistributeOff')
              }
            >
              <Route
                className={`w-4 h-4 ${queue.auto_distribute_eligible ? 'text-bambu-gray' : 'text-orange-400'}`}
              />
            </button>
            <button
              onClick={handlePauseResume}
              disabled={toggleQueueMutation.isPending || !hasPermission('queue:update_all')}
              className="p-1 rounded hover:bg-bambu-dark-tertiary transition-colors disabled:opacity-50"
              title={queueHalted ? t('queueCard.resumeQueue') : t('queueCard.pauseQueue')}
            >
              {toggleQueueMutation.isPending ? (
                <Loader2 className="w-4 h-4 text-bambu-gray animate-spin" />
              ) : queueHalted ? (
                <Play className="w-4 h-4 text-bambu-gray" />
              ) : (
                <Pause className="w-4 h-4 text-bambu-gray" />
              )}
            </button>
          </div>
        </div>

        {/* Current print section */}
        {queue.status === 'printing' && currentPrintName && status && (
          <div className="p-3 rounded-lg bg-bambu-dark">
            <div className="flex items-start gap-2">
              <div className="relative w-20 h-20 flex-shrink-0">
                {currentThumbnail ? (
                  <QueuedImg
                    src={withMediaToken(currentThumbnail)}
                    alt=""
                    className="w-full h-full rounded-lg object-cover bg-bambu-dark-tertiary"
                  />
                ) : (
                  <div className="w-full h-full rounded-lg bg-bambu-dark-tertiary" />
                )}
                {/* Paused overlay — large translucent pause glyph over a
                    dimmed preview, matching the printer card. */}
                {status.state === 'PAUSE' && (
                  <div className="absolute inset-0 flex items-center justify-center bg-black/35 rounded-lg pointer-events-none">
                    <Pause className="w-12 h-12 text-status-warning drop-shadow-md opacity-50" fill="currentColor" />
                  </div>
                )}
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 mb-1">
                  <p className="text-sm text-bambu-gray">{t('queueCard.currentPrint')}</p>
                  {currentItem?.source && currentItem.source !== 'bamdude_queue' && (
                    <span className="text-[10px] px-1 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 font-medium">
                      {t(`queue.source.${currentItem.source}`)}
                    </span>
                  )}
                </div>
                <p className="text-sm text-white truncate mb-2">{currentPrintName}</p>
                {/* Progress / ETA / layer fields are only live while the printer
                    is actually RUNNING or PAUSE. Between dispatch and the first
                    push_status tick (FINISH from the prior print, or PREPARE
                    while heating) the stale mc_percent would otherwise flash —
                    100% from the previous job for a few seconds before snapping
                    back to 0 (upstream #950286ad). */}
                {(status.state === 'RUNNING' || status.state === 'PAUSE') ? (
                  <>
                    <div className="flex items-center gap-2">
                      <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-2">
                        <div
                          className={`${status.state === 'PAUSE' ? 'bg-status-warning' : 'bg-bambu-green'} h-2 rounded-full transition-all`}
                          style={{ width: `${status.progress || 0}%` }}
                        />
                      </div>
                      <span className="text-sm text-white font-medium flex-shrink-0">
                        {Math.round(status.progress ?? 0)}%
                      </span>
                    </div>
                    <div className="flex items-center gap-2 mt-2 text-xs text-bambu-gray">
                      {status.remaining_time != null && status.remaining_time > 0 && (
                        <>
                          <span className="flex items-center gap-1">
                            <Clock className="w-3 h-3" />
                            {formatDuration(status.remaining_time * 60)}
                          </span>
                          <span className="text-bambu-green font-medium">
                            ETA {formatETA(status.remaining_time, timeFormat, t)}
                          </span>
                        </>
                      )}
                      {status.layer_num != null && status.total_layers != null && status.total_layers > 0 && (
                        <span className="flex items-center gap-1">
                          <Layers className="w-3 h-3" />
                          {status.layer_num}/{status.total_layers}
                        </span>
                      )}
                    </div>
                    <UsageProjection
                      printerId={queue.printer_id}
                      printing
                      archiveId={status.current_archive_id}
                    />
                  </>
                ) : (
                  <div className="flex items-center gap-2">
                    <div className="flex-1 bg-bambu-dark-tertiary rounded-full h-2">
                      <div className="bg-bambu-green h-2 rounded-full" style={{ width: '0%' }} />
                    </div>
                    <span className="text-sm text-white font-medium flex-shrink-0">0%</span>
                  </div>
                )}
              </div>
            </div>

            {/* Printer control buttons — work for both real queue items
                 AND virtual external/direct-dispatch items.  Printer state
                 (RUNNING / PAUSE) decides which button shows. */}
            {hasPermission('printers:control') && (
              <div className="flex items-center gap-1.5 mt-2 pt-2 border-t border-bambu-dark-tertiary">
                {status.state === 'PAUSE' || status.state === 'PAUSED' ? (
                  <button
                    onClick={() => resumePrintMutation.mutate()}
                    disabled={resumePrintMutation.isPending}
                    className="flex-1 py-1.5 px-2 rounded bg-bambu-green/10 hover:bg-bambu-green/20 text-bambu-green text-xs font-medium transition-colors disabled:opacity-50 flex items-center justify-center gap-1"
                    title={t('queueCard.resumePrint')}
                  >
                    {resumePrintMutation.isPending ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Play className="w-3.5 h-3.5" />
                    )}
                    <span>{t('queueCard.resumePrint')}</span>
                  </button>
                ) : (
                  <button
                    onClick={() => pausePrintMutation.mutate()}
                    disabled={pausePrintMutation.isPending}
                    className="flex-1 py-1.5 px-2 rounded bg-yellow-500/10 hover:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 text-xs font-medium transition-colors disabled:opacity-50 flex items-center justify-center gap-1"
                    title={t('queueCard.pausePrint')}
                  >
                    {pausePrintMutation.isPending ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Pause className="w-3.5 h-3.5" />
                    )}
                    <span>{t('queueCard.pausePrint')}</span>
                  </button>
                )}
                <button
                  onClick={() => {
                    if (window.confirm(t('queueCard.confirmStopPrint'))) {
                      stopPrintMutation.mutate();
                    }
                  }}
                  disabled={stopPrintMutation.isPending}
                  className="flex-1 py-1.5 px-2 rounded bg-red-500/10 hover:bg-red-500/20 text-red-700 dark:text-red-400 text-xs font-medium transition-colors disabled:opacity-50 flex items-center justify-center gap-1"
                  title={t('queueCard.stopPrint')}
                >
                  {stopPrintMutation.isPending ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Square className="w-3.5 h-3.5" />
                  )}
                  <span>{t('queueCard.stopPrint')}</span>
                </button>
              </div>
            )}
          </div>
        )}

        {/* Clear plate section */}
        {needsClearPlate && (
          <div>
            <PlateDefectsRow defects={queueDefects} className="mb-2" />
            {clearPlateMutation.isSuccess ? (
              <div className="w-full py-2 px-3 rounded-lg bg-bambu-green/10 border border-bambu-green/20 text-bambu-green text-sm flex items-center justify-center gap-2">
                <CircleCheck className="w-4 h-4" />
                {t('queue.plateReady')}
              </div>
            ) : (
              <div className="flex gap-2">
                {status?.repeat_available !== false && (
                  <button
                    onClick={() => queueDefects.answer(() => repeatPrintMutation.mutate())}
                    disabled={repeatPrintMutation.isPending || !hasPermission('printers:clear_plate') || !queueDefects.repeatReady}
                    className="flex-1 py-2 px-3 rounded-lg bg-bambu-green/20 border border-bambu-green/40 text-bambu-green hover:bg-bambu-green/30 transition-colors text-sm font-medium flex items-center justify-center gap-2 disabled:opacity-50"
                  >
                    {repeatPrintMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <RotateCcw className="w-4 h-4" />
                    )}
                    {queueDefects.repeatWithoutOrder ? t('orderFiling.repeatWithoutOrder') : t('queue.repeatPrint')}
                  </button>
                )}
                <button
                  onClick={() => queueDefects.answer(() => clearPlateMutation.mutate())}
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
        )}

        {/* Pending items list */}
        {pendingCount > 0 && (
          <div className="space-y-1">
            {selectedIds.size > 0 && (
              <div className="flex items-center gap-2 py-1.5 px-2 rounded bg-bambu-dark border border-bambu-dark-tertiary text-xs">
                <span className="text-white font-medium">
                  {t('queueCard.batch.nSelected', { count: selectedIds.size })}
                </span>
                <button
                  onClick={() => groupMutation.mutate([...selectedIds])}
                  disabled={selectedIds.size < 2 || groupMutation.isPending || !hasPermission('queue:update_all')}
                  className="ml-auto px-2 py-0.5 rounded bg-bambu-green/15 text-bambu-green hover:bg-bambu-green/25 disabled:opacity-40 flex items-center gap-1"
                  title={t('queueCard.batch.groupAsBatch')}
                >
                  <Layers className="w-3 h-3" />
                  {t('queueCard.batch.groupAsBatch')}
                </button>
                <button
                  onClick={clearSelection}
                  className="px-2 py-0.5 rounded text-bambu-gray hover:text-white"
                >
                  {t('queueCard.batch.clearSelection')}
                </button>
              </div>
            )}
            <DndContext sensors={dndSensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd}>
              <SortableContext items={renderedItems.map(i => i.id)} strategy={verticalListSortingStrategy}>
            {renderedItems.map((item: PrintQueueItem) => {
              // A clone keeps the row's order only while it is open (WS-13 E13 R11).
              const orderOpen = (item.project_status ?? 'active') === 'active';
              // Detect if this item is part of an active batch (≥2 pending siblings).
              const batchSize = item.batch_id
                ? pending.filter(p => p.batch_id === item.batch_id).length
                : 0;
              const isInBatch = batchSize >= 2;
              // Display number: 1-based sequential index within the full
              // pending list (not the DB position — raw positions can grow
              // unbounded over time as items are added/cloned/reordered).
              const displayNumber = pending.indexOf(item) + 1;
              // Position-based top/bottom detection — used to hide no-op
              // reorder buttons.  Based on the full `pending` list (not
              // `visibleItems`, which is sliced for the collapsed view).
              // For batched items, the entire block counts: the batch is
              // "at top" only when every sibling sits at the top.
              const siblingIds = item.batch_id
                ? new Set(pending.filter(p => p.batch_id === item.batch_id).map(p => p.id))
                : new Set([item.id]);
              const firstNonBlock = pending.find(p => !siblingIds.has(p.id));
              const lastNonBlock = [...pending].reverse().find(p => !siblingIds.has(p.id));
              const blockPositions = pending.filter(p => siblingIds.has(p.id)).map(p => p.position);
              const minBlockPos = Math.min(...blockPositions);
              const maxBlockPos = Math.max(...blockPositions);
              const isFirst = !firstNonBlock || minBlockPos < firstNonBlock.position;
              const isLast = !lastNonBlock || maxBlockPos > lastNonBlock.position;
              return (
                <PendingItemRow
                  key={item.id}
                  item={item}
                  targetModel={status?.effective_model || queue.printer_model}
                  onStart={() => startItemMutation.mutate(item.id)}
                  onCancel={() => cancelItemMutation.mutate(item.id)}
                  onMove={(direction) => reorderMutation.mutate({ id: item.id, direction })}
                  onBump={() => bumpMutation.mutate(item.id)}
                  onBumpBottom={() => bumpBottomMutation.mutate(item.id)}
                  onClone={(scope) =>
                    cloneMutation.mutate({ id: item.id, scope, keepOrder: keepsOrderOnCopy(item.project_id, hasPermission, orderOpen) })
                  }
                  cloneWithoutOrder={!keepsOrderOnCopy(item.project_id, hasPermission, orderOpen)}
                  onSkip={() => skipMutation.mutate(item.id)}
                  onToggleManualStart={() => toggleManualStartMutation.mutate(item.id)}
                  onEdit={onEditItem ? () => onEditItem(item) : undefined}
                  onCancelBatch={
                    item.batch_id ? () => cancelBatchMutation.mutate(item.batch_id!) : undefined
                  }
                  onCloneBatch={
                    item.batch_id
                      ? () =>
                          cloneBatchMutation.mutate({
                            batchId: item.batch_id!,
                            keepOrder: keepsOrderOnCopy(item.project_id, hasPermission, orderOpen),
                          })
                      : undefined
                  }
                  onUngroupBatch={
                    item.batch_id ? () => ungroupMutation.mutate(item.batch_id!) : undefined
                  }
                  selected={selectedIds.has(item.id)}
                  onToggleSelect={() => toggleSelect(item.id)}
                  isBatchFirst={isBatchFirst(item)}
                  batchCollapsed={!!item.batch_id && collapsedBatches.has(item.batch_id)}
                  onToggleBatchCollapse={
                    item.batch_id ? () => toggleBatchCollapse(item.batch_id!) : undefined
                  }
                  draggable={dragEnabled}
                  groupTime={sharedSlicerTime(pending.filter(p => p.batch_id === item.batch_id).map(p => p.print_time_seconds))}
                  batchSize={batchSize}
                  isInBatch={isInBatch}
                  isFirst={isFirst}
                  isLast={isLast}
                  displayNumber={displayNumber}
                  startPending={startItemMutation.isPending}
                  cancelPending={cancelItemMutation.isPending}
                  anyPending={
                    reorderMutation.isPending ||
                    bumpMutation.isPending ||
                    bumpBottomMutation.isPending ||
                    cloneMutation.isPending ||
                    skipMutation.isPending ||
                    toggleManualStartMutation.isPending
                  }
                  hasPermission={hasPermission}
                  t={t}
                />
              );
            })}
              </SortableContext>
            </DndContext>
            {/* Gradient fade + expand button */}
            {hiddenCount > 0 && !expanded && (
              <div className="relative">
                <div className="absolute inset-x-0 -top-4 h-6 bg-gradient-to-t from-bambu-dark-secondary to-transparent pointer-events-none" />
                <button
                  onClick={() => setExpanded(true)}
                  className="w-full flex items-center justify-center gap-1 py-1 text-xs text-bambu-gray hover:text-white transition-colors"
                >
                  <ChevronDown className="w-3 h-3" />
                  {t('queueCard.showMore', { count: hiddenCount })}
                </button>
              </div>
            )}
            {expanded && hiddenCount > 0 && (
              <button
                onClick={() => setExpanded(false)}
                className="w-full flex items-center justify-center gap-1 py-1 text-xs text-bambu-gray hover:text-white transition-colors"
              >
                <ChevronUp className="w-3 h-3" />
                {t('queueCard.showLess')}
              </button>
            )}
          </div>
        )}

        {/* Issues section — failed + cancelled + skipped items with retry / unskip */}
        {issueCount > 0 && (
          <IssuesSection
            queueId={queue.id}
            issueCount={issueCount}
            failedCount={issueCounts?.failed_count ?? 0}
            cancelledCount={issueCounts?.cancelled_count ?? 0}
            queueKey={['queue', queue.printer_id]}
            printerName={queue.printer_name ?? String(queue.printer_id)}
            hasPermission={hasPermission}
            canModify={canModify}
            t={t}
          />
        )}
        {queueSummaryError && !queueSummary && <p className="text-xs text-red-400">{t('queueCard.issues.summaryUnavailable')}</p>}
        {queueSummaryPending && !queueSummary && <p className="text-xs text-bambu-gray">{t('queueCard.issues.summaryLoading')}</p>}

        {/* Footer counters — clickable shortcut to archives filtered by this printer */}
        <Link
          to={`/archives?printer=${queue.printer_id}`}
          className="block text-xs text-bambu-gray hover:text-white pt-1 border-t border-bambu-dark-tertiary transition-colors"
          title={t('queueCard.footer.viewArchivesTitle')}
        >
          {t('queueCard.footer.pending', { count: queue.pending_count })}
          {' \u00B7 '}
          {t('queueCard.footer.done', { count: queue.completed_count })}
          {queue.failed_count > 0 && <>{' \u00B7 '}{t('queueCard.footer.failed', { count: queue.failed_count })}</>}
          {queue.cancelled_count > 0 && <>{' \u00B7 '}{t('queueCard.footer.cancelled', { count: queue.cancelled_count })}</>}
        </Link>
      </CardContent>
    </Card>
      {dropOverlay}
      {copyQueueModal}
      {libraryPicker}
      {dropPrintModal}
    </div>
  );
}

interface PendingItemRowProps {
  item: PrintQueueItem;
  targetModel?: string | null;
  onStart: () => void;
  onCancel: () => void;
  onMove: (direction: 'up' | 'down') => void;
  onBump: () => void;
  onBumpBottom: () => void;
  onClone: (scope: 'single' | 'batch') => void;
  /** The clone goes without the row's order — said on every clone entry before sending (Q-02). */
  cloneWithoutOrder?: boolean;
  onSkip: () => void;
  onToggleManualStart: () => void;
  onEdit?: () => void;
  onCancelBatch?: () => void;
  onCloneBatch?: () => void;
  onUngroupBatch?: () => void;
  selected: boolean;
  onToggleSelect: () => void;
  isBatchFirst: boolean;
  batchCollapsed: boolean;
  onToggleBatchCollapse?: () => void;
  draggable: boolean;
  batchSize: number;
  groupTime: number | null;
  isInBatch: boolean;
  isFirst: boolean;
  isLast: boolean;
  displayNumber: number;
  startPending: boolean;
  cancelPending: boolean;
  anyPending: boolean;
  hasPermission: (perm: Permission) => boolean;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

function PendingItemRow({
  item,
  targetModel,
  onStart,
  onCancel,
  onMove,
  onBump,
  onBumpBottom,
  onClone,
  cloneWithoutOrder = false,
  onSkip,
  onToggleManualStart,
  onEdit,
  onCancelBatch,
  onCloneBatch,
  onUngroupBatch,
  selected,
  onToggleSelect,
  isBatchFirst,
  batchCollapsed,
  onToggleBatchCollapse,
  draggable,
  batchSize,
  groupTime,
  isInBatch,
  isFirst,
  isLast,
  displayNumber,
  startPending,
  cancelPending,
  anyPending,
  hasPermission,
  t,
}: PendingItemRowProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuAnchorRef = useRef<HTMLButtonElement>(null);
  const menuPanelRef = useRef<HTMLDivElement>(null);
  const menuCoords = useAnchoredPosition(menuAnchorRef, menuOpen, undefined, menuPanelRef);
  useEffect(() => {
    if (!menuOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [menuOpen]);
  const [batchDialog, setBatchDialog] = useState<null | 'cancel' | 'clone'>(null);
  const navigate = useNavigate();
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: item.id,
  });
  const sortableStyle = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : undefined,
  };
  const canUpdate = hasPermission('queue:update_all');
  const canCreate = hasPermission('queue:create');
  const name = item.archive_name || item.library_file_name || `File #${item.archive_id || item.library_file_id}`;

  // Deterministic per-batch accent: hash batch_id → pick one of 6 hues.
  // All siblings of a batch get the same stripe + badge tint, different
  // batches in the same queue get different colors — grouping is visible
  // at a glance even when rows get reordered.
  const batchAccent = isInBatch && item.batch_id ? getBatchAccent(item.batch_id) : null;

  const handleCancel = () => {
    if (isInBatch && onCancelBatch) {
      setBatchDialog('cancel');
    } else {
      onCancel();
    }
  };

  const handleClone = () => {
    if (isInBatch && onCloneBatch) {
      setBatchDialog('clone');
    } else {
      onClone('single');
    }
  };

  return (
    <>
      <div
        ref={setNodeRef}
        className="flex items-center gap-1 py-1.5 px-1.5 rounded hover:bg-bambu-dark transition-colors group"
        style={{
          ...sortableStyle,
          ...(batchAccent ? { borderLeft: `3px solid ${batchAccent.color}`, paddingLeft: '0.5rem' } : {}),
        }}
        {...(draggable ? attributes : {})}
      >
        {draggable && (
          <button
            {...listeners}
            className="p-0.5 -ml-1 rounded text-bambu-gray hover:text-white cursor-grab active:cursor-grabbing touch-none flex-shrink-0"
            title={t('queueCard.actions.drag')}
            aria-label={t('queueCard.actions.drag')}
          >
            <GripVertical className="w-3.5 h-3.5" />
          </button>
        )}
        {canUpdate && (
          <button
            onClick={onToggleSelect}
            className="flex-shrink-0 text-bambu-gray hover:text-white"
            title={t('queueCard.batch.select')}
            aria-pressed={selected}
          >
            {selected ? (
              <SelectionBox checked={true} className="w-3.5 h-3.5" />
            ) : (
              <SelectionBox checked={false} className="w-3.5 h-3.5" />
            )}
          </button>
        )}
        {isInBatch && isBatchFirst && onToggleBatchCollapse && (
          <button
            onClick={onToggleBatchCollapse}
            className="flex-shrink-0 text-bambu-gray hover:text-white"
            title={batchCollapsed ? t('queueCard.batch.expand') : t('queueCard.batch.collapse')}
          >
            {batchCollapsed ? (
              <ChevronRight className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </button>
        )}
        <span className="text-xs text-bambu-gray w-5 text-right flex-shrink-0">
          {displayNumber}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1">
            {(() => {
              // Build-plate indicator so the operator knows which plate to mount
              // before walking to the printer (#1281). Icon-only to fit the
              // compact row; the label is on hover. Hidden when the 3MF carries
              // no curr_bed_type or the slicer used an unknown label.
              //
              // The plate and source icons precede the name on the same line.
              const bed = getBedTypeInfo(item.bed_type);
              if (!bed) return null;
              return (
                <img
                  src={bed.icon}
                  alt={bed.label}
                  title={bed.label}
                  className="w-3.5 h-3.5 object-contain flex-shrink-0"
                />
              );
            })()}
            {item.manual_start && (
              <span className="text-[9px] px-1 rounded bg-yellow-400/20 text-yellow-700 dark:text-yellow-400 font-medium flex-shrink-0">
                M
              </span>
            )}
            {/* Does this job own the bytes it prints (m173)? Same place and
                same size as the plate icon above, for the same reason: it lines
                up down the column and the row keeps its geometry. Renders
                nothing at all for an external print or an older server. */}
            <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
            <QueueSourceIndicator
              state={item.source_storage}
              className="w-3 h-3"
            />
            <p className="min-w-0 text-xs text-white truncate flex-1" title={name}>{name}</p>
          </div>
          <div className="flex flex-wrap items-center gap-1">
            <ModelCompatChip fileModel={item.sliced_for_model} targetModel={targetModel} />
            <OnPreviousVersionMark item={item} />
            {isInBatch && batchAccent && (
              <span className={`text-[9px] px-1 rounded ${batchAccent.badge} font-medium`}>
                {t('queueCard.batch.label', { count: batchSize })}
              </span>
            )}
          </div>
          {item.waiting_reason && (
            <p className="text-[10px] text-yellow-700 dark:text-yellow-400 break-words"><QueueWaitReason item={item} /></p>
          )}
        </div>
        {/* Primary actions stay visible on touch screens; reorder, edit and
            cancellation remain available in the always-visible overflow menu. */}
        <div className="flex items-center gap-0.5 flex-shrink-0">
          <QueueDuration seconds={isInBatch && batchCollapsed ? groupTime : item.print_time_seconds} group={isInBatch && batchCollapsed} />
          {!(isInBatch && batchCollapsed) && <MoveToAutoButton item={item} />}
          {item.manual_start && (
            <button
              onClick={onStart}
              disabled={startPending || !canUpdate}
              className="p-0.5 rounded hover:bg-bambu-green/20 text-bambu-green disabled:opacity-50"
              title={t('queueCard.startItem')}
            >
              <Play className="w-3.5 h-3.5" />
            </button>
          )}
          <div className="relative">
            <button
              ref={menuAnchorRef}
              onClick={() => setMenuOpen(v => !v)}
              aria-expanded={menuOpen}
              disabled={anyPending}
              className="p-1.5 rounded hover:bg-bambu-dark-tertiary text-bambu-gray-light disabled:opacity-30"
              title={t('queueCard.actions.more')}
            >
              <MoreVertical className="w-3.5 h-3.5" />
            </button>
            {menuOpen && createPortal(
              <>
                {/* not-a-modal: menu */}
                <div className="fixed inset-0 z-40" onClick={() => setMenuOpen(false)} />
                {/* Escape card paint containment and transformed virtual rows. */}
                <div ref={menuPanelRef}
                  style={{ position: 'fixed', ...menuCoords, visibility: menuCoords ? 'visible' : 'hidden', overflowY: 'auto' }}
                  className="z-[49] min-w-[180px] rounded-md bg-bambu-dark-secondary border border-bambu-dark-tertiary shadow-xl py-1 text-xs">
                  {[
                    ...(!isFirst ? [
                      { label: t('queueCard.actions.moveUp'), run: () => onMove('up') },
                      { label: t('queueCard.actions.bumpTop'), run: onBump },
                    ] : []),
                    ...(!isLast ? [
                      { label: t('queueCard.actions.moveDown'), run: () => onMove('down') },
                      { label: t('queueCard.actions.bumpBottom'), run: onBumpBottom },
                    ] : []),
                    ...(onEdit ? [{ label: t('queueCard.editItem'), run: onEdit }] : []),
                  ].map(action => <button key={action.label} disabled={anyPending || !canUpdate}
                    onClick={() => { setMenuOpen(false); action.run(); }}
                    className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40">
                    {action.label}
                  </button>)}
                  {item.archive_id && (
                    <>
                      <button
                        onClick={() => {
                          setMenuOpen(false);
                          // By id: a name is not an identity, and the page reads `highlight`.
                          navigate(`/archives?highlight=${item.archive_id}`);
                        }}
                        className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark"
                      >
                        {t('queueCard.actions.viewArchive')}
                      </button>
                      <div className="border-t border-bambu-dark-tertiary my-1" />
                    </>
                  )}
                  <button disabled={cancelPending || !canUpdate}
                    onClick={() => { setMenuOpen(false); handleCancel(); }}
                    className="w-full text-left px-3 py-1.5 text-red-700 dark:text-red-400 hover:bg-red-500/10 disabled:opacity-40">
                    {t('queueCard.cancelItem')}
                  </button>
                  <button
                    disabled={!canCreate}
                    onClick={() => {
                      setMenuOpen(false);
                      handleClone();
                    }}
                    className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent"
                  >
                    {t('queueCard.actions.clone')}
                    {cloneWithoutOrder && t('orderFiling.copySuffix')}
                  </button>
                  <button
                    disabled={!canUpdate}
                    onClick={() => {
                      setMenuOpen(false);
                      onSkip();
                    }}
                    className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent"
                  >
                    {t('queueCard.actions.skip')}
                  </button>
                  <button
                    disabled={!canUpdate}
                    onClick={() => {
                      setMenuOpen(false);
                      onToggleManualStart();
                    }}
                    className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent"
                  >
                    {item.manual_start
                      ? t('queueCard.actions.unsetManualStart')
                      : t('queueCard.actions.setManualStart')}
                  </button>
                  {isInBatch && (
                    <>
                      <div className="border-t border-bambu-dark-tertiary my-1" />
                      {onUngroupBatch && (
                        <button
                          disabled={!canUpdate}
                          onClick={() => {
                            setMenuOpen(false);
                            onUngroupBatch();
                          }}
                          className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent flex items-center gap-2"
                        >
                          <Ungroup className="w-3.5 h-3.5" />
                          {t('queueCard.batch.ungroup')}
                        </button>
                      )}
                      <button
                        disabled={!canCreate}
                        onClick={() => {
                          setMenuOpen(false);
                          if (onCloneBatch) onCloneBatch();
                        }}
                        className="w-full text-left px-3 py-1.5 text-white hover:bg-bambu-dark disabled:opacity-40 disabled:hover:bg-transparent"
                      >
                        {t('queueCard.batch.cloneBatch')}
                        {cloneWithoutOrder && t('orderFiling.copySuffix')}
                      </button>
                      <button
                        disabled={!canUpdate}
                        onClick={() => {
                          setMenuOpen(false);
                          if (onCancelBatch) onCancelBatch();
                        }}
                        className="w-full text-left px-3 py-1.5 text-red-700 dark:text-red-400 hover:bg-red-500/10 disabled:opacity-40 disabled:hover:bg-transparent"
                      >
                        {t('queueCard.batch.cancelBatch')}
                      </button>
                    </>
                  )}
                </div>
              </>, document.body,
            )}
          </div>

        </div>
      </div>
      {batchDialog === 'cancel' && (
        <BatchActionDialog
          open
          onClose={() => setBatchDialog(null)}
          batchSize={batchSize}
          title={t('queueCard.batch.cancelTitle')}
          applyAllLabel={t('queueCard.batch.cancelAll', { count: batchSize })}
          applyOneLabel={t('queueCard.batch.cancelOne')}
          applyAllDanger
          onApplyAll={() => {
            setBatchDialog(null);
            if (onCancelBatch) onCancelBatch();
          }}
          onApplyOne={() => {
            setBatchDialog(null);
            onCancel();
          }}
        />
      )}
      {batchDialog === 'clone' && (
        <BatchActionDialog
          open
          onClose={() => setBatchDialog(null)}
          batchSize={batchSize}
          title={t('queueCard.batch.cloneTitle')}
          applyAllLabel={`${t('queueCard.batch.cloneAll', { count: batchSize })}${cloneWithoutOrder ? t('orderFiling.copySuffix') : ''}`}
          applyOneLabel={`${t('queueCard.batch.cloneOne')}${cloneWithoutOrder ? t('orderFiling.copySuffix') : ''}`}
          onApplyAll={() => {
            setBatchDialog(null);
            if (onCloneBatch) onCloneBatch();
          }}
          onApplyOne={() => {
            setBatchDialog(null);
            onClone('single');
          }}
        />
      )}
    </>
  );
}


interface IssuesSectionProps {
  queueId: number;
  issueCount: number;
  failedCount: number;
  cancelledCount: number;
  queueKey: (string | number)[];
  printerName: string;
  hasPermission: (perm: Permission) => boolean;
  canModify: (resource: 'queue', action: 'delete', createdById: number | null | undefined) => boolean;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

/**
 * Collapsible section under pending items showing failed + cancelled +
 * skipped items with retry / unskip / remove-from-queue affordances.
 *
 * Collapsed by default — summary only.  Expands on click.  Each row
 * has its own mutation state. Bulk deletion covers failed + cancelled;
 * bulk retry covers failed only and uses the ordinary per-item Retry.
 * Both load every page before freezing the IDs for confirmation.
 */
export function IssuesSection({
  queueId,
  issueCount,
  failedCount,
  cancelledCount,
  queueKey,
  printerName,
  hasPermission,
  canModify,
  t,
}: IssuesSectionProps) {
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const [open, setOpen] = useState(false);
  const [loadingAction, setLoadingAction] = useState<'delete' | 'retry' | null>(null);
  const loadingAll = loadingAction !== null;
  const bulkLoadRef = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; bulkLoadRef.current?.abort(); };
  }, []);

  const details = useInfiniteQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queue', 'issues', queueId],
    queryFn: ({ pageParam, signal }) => farmRead(`queue-issues-${queueId}-${pageParam ?? 'first'}`, signal,
      owned => api.getQueueIssues(queueId, { cursor: pageParam ?? undefined, limit: 50, signal: owned })),
    initialPageParam: null as number | null,
    getNextPageParam: page => page.next_cursor,
    enabled: open,
    refetchInterval: open ? query => farmPollInterval(30_000, query) : false,
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });
  const issueItems = details.data?.pages.flatMap(page => page.items) ?? [];
  const failedItems = issueItems.filter(item => item.status === 'failed');
  const cancelledItems = issueItems.filter(item => item.status === 'cancelled');
  const skippedItems = issueItems.filter(item => item.status === 'skipped');

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: queueKey });
    invalidateQueueViews(queryClient);
  };

  const retryMutation = useMutation({
    mutationFn: (id: number) => api.retryQueueItem(id),
    onSuccess: () => {
      invalidate();
      showToast(t('queueCard.toast.retrying'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  const unskipMutation = useMutation({
    mutationFn: (id: number) => api.unskipQueueItem(id),
    onSuccess: () => {
      invalidate();
      showToast(t('queueCard.toast.unskipped'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  const removeMutation = useMutation({
    mutationFn: (id: number) => api.removeFromQueue(id),
    onSuccess: () => {
      invalidate();
      showToast(t('queueCard.toast.removed'), 'success');
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });

  // The bulk action fetches every page before asking for confirmation. A
  // partial rendered page must never masquerade as "all".
  // Frozen at the click: the lists refetch behind the open dialog, and a row
  // that failed after the operator looked must not ride along unseen.
  const [confirmDeleteAll, setConfirmDeleteAll] = useState<{
    ids: number[];
    failed: number;
    cancelled: number;
  } | null>(null);
  const [confirmRetryAll, setConfirmRetryAll] = useState<{
    ids: number[];
    failed: number;
    cancelled: number[];
    // Rows a plate gate waits on: never sent, but named in the confirmation and the result (spec A4).
    held: number;
  } | null>(null);
  const retryAllInFlight = useRef(false);

  // Mutation callbacks own the request/result even if a virtualized card unmounts.
  const retryRequests = useIsMutating({ mutationKey: ['queue-bulk-retry', queueId] });
  const retryAllMutation = useMutation({
    mutationKey: ['queue-bulk-retry', queueId],
    mutationFn: (selection: NonNullable<typeof confirmRetryAll>) => api.bulkRetryQueueItems(queueId, selection.ids, selection.cancelled),
    onSuccess: (result, selection) => {
      const ids = selection.ids;
      if (mounted.current) setConfirmRetryAll(null);
      const complete = result.retried.length === ids.length;
      const summary = t(complete ? 'queueCard.issues.retryAllDone' : 'queueCard.issues.retryAllPartial', { count: result.retried.length, total: ids.length });
      // What the server left in place, plus the rows held for their plate answer that were never sent.
      const left = new Map<string, number>();
      for (const row of result.left_in_place) left.set(row.reason, (left.get(row.reason) ?? 0) + 1);
      if (selection.held) left.set('plate_answer_required', (left.get('plate_answer_required') ?? 0) + selection.held);
      const reasons = [...left].map(([reason, count]) => t(`queueCard.issues.retryReasons.${reason}`, { count }));
      if (result.not_attempted.length) reasons.push(t('queueCard.issues.retryNotAttempted', { count: result.not_attempted.length }));
      showToast([summary, ...reasons].join(' '), complete && !selection.held ? 'success' : 'warning');
    },
    onError: (error: Error) => {
      if (mounted.current) setConfirmRetryAll(null);
      showToast(error instanceof ApiError && error.code === 'stale_execution_claim'
        ? t('printStateRecovery.staleClaim', { archive: error.archiveId ?? '—' })
        : t('queueCard.issues.retryAllUnknown'), 'warning');
    },
    onSettled: () => { retryAllInFlight.current = false; invalidate(); },
  });
  const retryAllBusy = retryRequests > 0 || retryAllMutation.isPending || confirmRetryAll !== null;
  const retryRowsBusy = retryAllBusy || loadingAction === 'retry';

  const deleteAllMutation = useMutation({
    mutationFn: (ids: number[]) => api.bulkDeleteQueueItems(ids),
    onSuccess: (res) => {
      setConfirmDeleteAll(null);
      invalidate();
      if (res.deleted_count === 0) {
        showToast(t('queueCard.toast.issuesNoneRemoved'), 'info');
        return;
      }
      showToast(t('queueCard.toast.issuesDeleted', { count: res.deleted_count }), 'success');
      if (res.skipped_count > 0) {
        showToast(t('queueCard.toast.issuesLeft', { count: res.skipped_count }), 'info');
      }
    },
    onError: (err: Error) => {
      setConfirmDeleteAll(null);
      showToast(err.message, 'error');
    },
  });

  const loadAllForAction = async (action: 'delete' | 'retry') => {
    bulkLoadRef.current?.abort();
    const controller = new AbortController();
    bulkLoadRef.current = controller;
    setLoadingAction(action);
    try {
      const rows: PrintQueueItem[] = [];
      let cursor: number | undefined;
      do {
        const page = await api.getQueueIssues(queueId, { cursor, limit: 100, signal: controller.signal });
        rows.push(...page.items);
        cursor = page.next_cursor ?? undefined;
      } while (cursor !== undefined);
      if (controller.signal.aborted) return;
      if (action === 'retry') {
        // A row the printer's plate gate waits on is answered on the printer card, never retried here.
        const candidate = (item: PrintQueueItem) =>
          (item.status === 'failed' || item.status === 'cancelled') && !isStaleClaim(item.error_code)
          && item.returned_receipt_identity == null;
        const retryable = (item: PrintQueueItem) => candidate(item) && !item.plate_answer_required;
        const failed = rows.filter(item => item.status === 'failed' && retryable(item));
        const cancelled = rows.filter(item => item.status === 'cancelled' && retryable(item));
        const held = new Set(rows.filter(item => candidate(item) && item.plate_answer_required).map(item => item.id)).size;
        const ids = [...new Set([...failed, ...cancelled].map(item => item.id))];
        if (!ids.length) showToast(held ? t('queueCard.issues.retryAllOnlyHeld', { count: held }) : t('queueCard.issues.retryAllNone'), 'info');
        else setConfirmRetryAll({ ids, failed: new Set(failed.map(item => item.id)).size, cancelled: [...new Set(cancelled.map(item => item.id))], held });
        return;
      }
      const failed = rows.filter(item => item.status === 'failed' && canModify('queue', 'delete', item.created_by_id));
      const cancelled = rows.filter(item => item.status === 'cancelled' && canModify('queue', 'delete', item.created_by_id));
      if (failed.length + cancelled.length === 0) {
        showToast(t('queueCard.toast.issuesNoneRemoved'), 'info');
        return;
      }
      setConfirmDeleteAll({
        ids: [...failed, ...cancelled].map(item => item.id),
        failed: failed.length,
        cancelled: cancelled.length,
      });
    } catch (error) {
      if (!controller.signal.aborted) showToast((error as Error).message, 'error');
    } finally {
      if (bulkLoadRef.current === controller) {
        bulkLoadRef.current = null;
        setLoadingAction(null);
      }
    }
  };
  const canUpdate = hasPermission('queue:update_all');

  return (
    <div className="space-y-1 pt-1">
      <div className="flex flex-wrap items-center gap-1">
        <button
          onClick={() => {
            if (open) bulkLoadRef.current?.abort();
            setOpen(v => !v);
          }}
          className="flex-1 flex items-center gap-1 text-xs text-bambu-gray hover:text-white transition-colors"
        >
          {open ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
          <AlertCircle className="w-3 h-3 text-yellow-600 dark:text-yellow-400" />
          <span>{t('queueCard.issues.header', { count: issueCount })}</span>
        </button>
        {canUpdate && failedCount + cancelledCount > 0 && <button
          onClick={e => {
            e.stopPropagation();
            if (loadingAction === 'retry') bulkLoadRef.current?.abort();
            else void loadAllForAction('retry');
          }}
          disabled={deleteAllMutation.isPending || retryAllBusy || !!confirmDeleteAll ||
            retryMutation.isPending || removeMutation.isPending || unskipMutation.isPending ||
            (loadingAll && loadingAction !== 'retry')}
          className="flex shrink-0 items-center gap-1 whitespace-nowrap px-1.5 py-0.5 rounded text-[11px] text-bambu-green hover:bg-bambu-green/20 disabled:opacity-50"
        >
          <RotateCcw className="w-3 h-3" />
          {loadingAction === 'retry' ? t('queueCard.issues.cancelLoading') : t('queueCard.issues.retryAllStart')}
        </button>}
        {(hasPermission('queue:delete_all') || hasPermission('queue:delete_own')) && issueCount > 0 && (
          <button
            onClick={(e) => {
              e.stopPropagation();
              if (loadingAll) bulkLoadRef.current?.abort();
              else void loadAllForAction('delete');
            }}
            disabled={deleteAllMutation.isPending || retryAllBusy || (loadingAll && loadingAction !== 'delete')}
            className="flex shrink-0 items-center gap-1 whitespace-nowrap px-1.5 py-0.5 rounded text-[11px] text-red-700 dark:text-red-400 hover:bg-red-500/20 disabled:opacity-50"
          >
            <Trash2 className="w-3 h-3" />
            {loadingAction === 'delete' ? t('queueCard.issues.cancelLoading') : t('queueCard.issues.deleteAllStart')}
          </button>
        )}
      </div>
      {open && (
        <div className="space-y-1">
          {details.isPending && <p className="text-xs text-bambu-gray">{t('common.loading')}</p>}
          {details.isError && <button onClick={() => void details.refetch()} className="text-xs text-red-400">{t('queueCard.issues.loadError')}</button>}
          {failedItems.map(item => {
            const name = item.archive_name || item.library_file_name || `File #${item.archive_id || item.library_file_id}`;
            return (
              <div key={item.id} className="flex items-center gap-2 py-1 px-2 rounded bg-red-500/5 group">
                <X className="w-3 h-3 text-red-600 dark:text-red-400 flex-shrink-0" />
                {/* A failed row keeps its saved file ON PURPOSE, so Retry has
                    something to print — the tooltip says so where the operator
                    is looking at the row that is holding it (spec §10). */}
                <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
          <QueueSourceIndicator
                  state={item.source_storage}
                  held
                  className="w-3 h-3"
                />
                <div className="min-w-0 flex-1">
                  <p className="text-xs text-white truncate">{name}</p>
                  {(item.error_message || item.error_code) && (
                    // The row's closed class beside its detail (post-rebuild D-R6).
                    <p className="text-[10px] text-red-700 dark:text-red-400 truncate" title={failureText(t, item.error_code, item.error_message, item.archive_id)}>
                      {failureText(t, item.error_code, item.error_message, item.archive_id)}
                    </p>
                  )}
                  <AutoQueueReturnInfo returned={item.returned_receipt_identity != null} ordinal={item.return_ordinal} reason={item.return_refusal_code} kind={item.return_kind} autoItemId={item.returned_auto_item_id} />
                </div>
                <div className="flex items-center gap-0.5 flex-shrink-0">
                  {item.return_kind !== 'unsent' && <button
                    onClick={() => retryMutation.mutate(item.id)}
                    disabled={retryMutation.isPending || retryRowsBusy || !canUpdate || isStaleClaim(item.error_code) || item.returned_receipt_identity != null || !!item.plate_answer_required}
                    className="p-0.5 rounded hover:bg-bambu-green/20 text-bambu-green disabled:opacity-50"
                    title={item.plate_answer_required ? t('queueCard.actions.answerPlateFirst') : t('queueCard.actions.retry')}
                  >
                    <Play className="w-3.5 h-3.5" />
                  </button>}
                  <button
                    onClick={() => removeMutation.mutate(item.id)}
                    disabled={removeMutation.isPending || retryRowsBusy}
                    className="p-0.5 rounded hover:bg-red-500/20 text-red-700 dark:text-red-400 disabled:opacity-50"
                    title={t('queueCard.actions.remove')}
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
          {cancelledItems.map(item => {
            const name = item.archive_name || item.library_file_name || `File #${item.archive_id || item.library_file_id}`;
            return (
              <div key={item.id} className="flex items-center gap-2 py-1 px-2 rounded bg-bambu-dark-tertiary/40 group">
                <Ban className="w-3 h-3 text-bambu-gray flex-shrink-0" />
                <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
          <QueueSourceIndicator
                  state={item.source_storage}
                  held
                  className="w-3 h-3"
                />
                <div className="min-w-0 flex-1">
                  <p className="text-xs text-white truncate">{name}</p>
                  {(item.error_message || item.error_code) && (
                    <p className="text-[10px] text-bambu-gray truncate">{failureText(t, item.error_code, item.error_message, item.archive_id)}</p>
                  )}
                  <AutoQueueReturnInfo returned={item.returned_receipt_identity != null} ordinal={item.return_ordinal} reason={item.return_refusal_code} />
                </div>
                <div className="flex items-center gap-0.5 flex-shrink-0">
                  <button
                    onClick={() => retryMutation.mutate(item.id)}
                    disabled={retryMutation.isPending || retryRowsBusy || !canUpdate || isStaleClaim(item.error_code) || item.returned_receipt_identity != null || !!item.plate_answer_required}
                    className="p-0.5 rounded hover:bg-bambu-green/20 text-bambu-green disabled:opacity-50"
                    title={item.plate_answer_required ? t('queueCard.actions.answerPlateFirst') : t('queueCard.actions.restart')}
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                  </button>
                  <button
                    onClick={() => removeMutation.mutate(item.id)}
                    disabled={removeMutation.isPending || retryRowsBusy}
                    className="p-0.5 rounded hover:bg-red-500/20 text-red-700 dark:text-red-400 disabled:opacity-50"
                    title={t('queueCard.actions.remove')}
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
          {skippedItems.map(item => {
            const name = item.archive_name || item.library_file_name || `File #${item.archive_id || item.library_file_id}`;
            return (
              <div key={item.id} className="flex items-center gap-2 py-1 px-2 rounded bg-yellow-500/5 group">
                <Pause className="w-3 h-3 text-yellow-600 dark:text-yellow-400 flex-shrink-0" />
                <AutoEjectBadge mode={item.auto_eject} settings={item.auto_eject_settings} />
          <QueueSourceIndicator
                  state={item.source_storage}
                  held
                  className="w-3 h-3"
                />
                <div className="min-w-0 flex-1">
                  <p className="text-xs text-white truncate">{name}</p>
                </div>
                <div className="flex items-center gap-0.5 flex-shrink-0">
                  <button
                    onClick={() => unskipMutation.mutate(item.id)}
                    disabled={unskipMutation.isPending || retryRowsBusy || !canUpdate}
                    className="p-0.5 rounded hover:bg-bambu-green/20 text-bambu-green disabled:opacity-50"
                    title={t('queueCard.actions.unskip')}
                  >
                    <Play className="w-3.5 h-3.5" />
                  </button>
                  <button
                    onClick={() => removeMutation.mutate(item.id)}
                    disabled={removeMutation.isPending || retryRowsBusy}
                    className="p-0.5 rounded hover:bg-red-500/20 text-red-700 dark:text-red-400 disabled:opacity-50"
                    title={t('queueCard.actions.remove')}
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
          {details.hasNextPage && (
            <button onClick={() => void details.fetchNextPage()} disabled={details.isFetchingNextPage} className="text-xs text-bambu-green">
              {details.isFetchingNextPage ? t('common.loading') : t('queueCard.issues.loadMore')}
            </button>
          )}
        </div>
      )}
      {confirmRetryAll && <ConfirmModal
        title={t('queueCard.issues.retryAllTitle')}
        message={[t('queueCard.issues.retryAllMessage', { count: confirmRetryAll.ids.length,
          failed: confirmRetryAll.failed, cancelled: confirmRetryAll.cancelled.length, printer: printerName }),
        ...(confirmRetryAll.held ? [t('queueCard.issues.retryReasons.plate_answer_required', { count: confirmRetryAll.held })] : []),
        ].join('\n')}
        confirmText={t('queueCard.issues.retryAllConfirm')}
        isLoading={retryAllMutation.isPending}
        loadingText={t('queueCard.issues.retryAllSending')}
        onConfirm={() => {
          if (retryAllInFlight.current) return;
          retryAllInFlight.current = true;
          retryAllMutation.mutate(confirmRetryAll);
        }}
        onCancel={() => setConfirmRetryAll(null)}
      />}
      {confirmDeleteAll && (
        <ConfirmModal
          title={t('queueCard.issues.deleteAllTitle')}
          message={t('queueCard.issues.deleteAllMessage', {
            failed: confirmDeleteAll.failed,
            cancelled: confirmDeleteAll.cancelled,
            printer: printerName,
          })}
          confirmText={t('queueCard.issues.deleteAllConfirm')}
          variant="danger"
          isLoading={deleteAllMutation.isPending}
          onConfirm={() => deleteAllMutation.mutate(confirmDeleteAll.ids)}
          onCancel={() => setConfirmDeleteAll(null)}
        >
          {/* The require_previous_success gate (m116) reads the newest
              unacknowledged failure among these rows; deleting it is the
              operator's acknowledgement, and the dialog says what it releases. */}
          {confirmDeleteAll.failed > 0 && (
            <p className="text-sm text-yellow-700 dark:text-yellow-400">{t('queueCard.issues.deleteAllGate')}</p>
          )}
        </ConfirmModal>
      )}
    </div>
  );
}
