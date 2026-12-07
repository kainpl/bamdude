import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useQueries, useQuery } from '@tanstack/react-query';
import { DndContext, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core';
import { SortableContext, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { Activity, Calendar, Clock, FlaskConical, Group as GroupIcon, List, Printer, RefreshCw, X } from 'lucide-react';
import { api } from '../api/client';
import type { AutoQueueItem, PrinterQueue, PrinterStatus, PrintQueueItem } from '../api/client';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay, farmStatusPollInterval } from '../api/farmReadBudget';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { FarmQueueScope } from '../hooks/FarmQueueScope';
import { useMountedPrinterPriority } from '../hooks/useMountedPrinterPriority';
import { aBoolean, aStringList, oneOf, usePersistedPrefs, type PrefsSchema } from '../hooks/usePersistedPrefs';
import { usePendingQueueItems, usePrintingQueueItems, useQueueSummary } from '../hooks/useQueueItems';
import type { TimeFormat } from '../utils/date';
import { ConfirmModal } from '../components/ConfirmModal';
import { LoadingBlock } from '../components/LoadingBlock';
import { PrintModal } from '../components/PrintModal';
import { SelectionBox } from '../components/SelectionBox';
import { QueueTimelineView } from '../components/Queue/QueueTimelineView';
import { ActivePrintRow } from '../components/QueueNew/ActivePrintRow';
import { FailedEntries } from '../components/QueueNew/FailedQueueRow';
import { QueueGroupRow } from '../components/QueueNew/QueueGroupRow';
import { AutoSection, PrinterSection } from '../components/QueueNew/QueueSections';
import { QueueRow, type DragHandle } from '../components/QueueNew/QueueRow';
import { buildQueueModel, entryRows, reorderLane, type ActiveRow, type Entry, type FinishedRow, type Lane, type Row } from '../components/QueueNew/model';
import { FinishedPrintRow } from '../components/QueueNew/FinishedPrintRow';
import { useQueueActions } from '../components/QueueNew/useQueueActions';
import { useDemoQueue } from '../components/QueueNew/useDemoQueue';
import { DemoModeContext } from '../components/QueueNew/demoMode';

type View = 'list' | 'printer' | 'timeline';
const VIEWS: { id: View; icon: typeof List; label: string }[] = [
  { id: 'list', icon: List, label: 'queueNew.view.list' },
  { id: 'printer', icon: Printer, label: 'queueNew.view.byPrinter' },
  { id: 'timeline', icon: Activity, label: 'queueNew.view.timeline' },
];
const parseView = oneOf<View>(['list', 'printer', 'timeline']);

/**
 * How this viewer last left the page, kept as one object: a new display option is one more field
 * here, in `PREFS_DEFAULTS` and in `PREFS_SCHEMA` — nothing else reads or writes the storage.
 */
interface QueuePagePrefs extends Record<string, unknown> {
  view: View;
  /** The made-up jobs over the real printers. */
  demo: boolean;
  /** The sections «By printer» shows folded to their header: a printer queue's id, or `auto`. */
  collapsed: string[];
}
const QUEUE_PREFS_KEY = 'queueNewPrefs';
const PREFS_DEFAULTS: QueuePagePrefs = { view: 'list', demo: true, collapsed: [] };
const PREFS_SCHEMA: PrefsSchema<QueuePagePrefs> = { view: parseView, demo: aBoolean, collapsed: aStringList };

/** A sortable shell: the entry's frame takes the node ref, its grip the listeners. */
function Sortable({ id, disabled, children }: {
  id: string;
  disabled: boolean;
  children: (props: { drag?: DragHandle; frameRef: (node: HTMLElement | null) => void; style: React.CSSProperties }) => ReactNode;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id, disabled });
  return <>{children({
    drag: disabled ? undefined : { attributes, listeners },
    frameRef: setNodeRef,
    style: { transform: CSS.Transform.toString(transform), transition, opacity: isDragging ? 0.5 : undefined, position: 'relative', zIndex: isDragging ? 10 : undefined },
  })}</>;
}

export function QueueNewPage() {
  useMountedPrinterPriority('queues');
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const [searchParams] = useSearchParams();
  const { hash } = useLocation();
  const navigate = useNavigate();
  const realActions = useQueueActions();

  const [prefs, updatePrefs] = usePersistedPrefs(QUEUE_PREFS_KEY, PREFS_DEFAULTS, PREFS_SCHEMA);
  // The demo: made-up jobs over the real printers, so the page can be judged with a full farm's load.
  const demo = prefs.demo;
  const toggleDemo = () => updatePrefs({ demo: !demo });

  // A link may name the view (?view=); otherwise the one this viewer last chose.
  const [view, setView] = useState<View>(() => parseView(searchParams.get('view')) ?? prefs.view);
  useEffect(() => {
    if (searchParams.get('view') === view) return;
    const next = new URLSearchParams(searchParams);
    next.set('view', view);
    navigate({ search: next.toString(), hash }, { replace: true });
  }, [view, searchParams, hash, navigate]);
  const changeView = (next: View) => {
    setView(next);
    updatePrefs({ view: next });
  };

  // Expected start times move with the clock.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const { data: queues, isLoading } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queues'],
    queryFn: ({ signal }) => farmRead('queues', signal, owned => api.getQueues({ signal: owned })),
    refetchInterval: query => farmPollInterval(15_000, query),
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });
  const { data: realPending } = usePendingQueueItems(!demo);
  const { data: realPrinting } = usePrintingQueueItems(!demo);
  const queueSummary = useQueueSummary(true, false);
  const { data: realAutoItems } = useQuery({
    ...farmQueryResumeOptions,
    enabled: !demo,
    queryKey: ['auto-queue', 'pending,failed'],
    queryFn: ({ signal }) => farmRead('auto-queue-pending-failed', signal,
      owned => api.getAutoQueue('pending,failed', undefined, { signal: owned })),
    refetchInterval: query => farmPollInterval(15_000, query),
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, staleTime: 60_000 });
  const shortestFirst = settings?.queue_shortest_first === true;
  // The farm's «Group batches» (on unless switched off): off, every copy is its own row and moves alone.
  const groupBatches = settings?.queue_group_batches !== false;
  const timeFormat = (settings?.time_format ?? 'system') as TimeFormat;

  // The same printerStatus key the Printers page and the queue cards read: one fetch per printer.
  const statusResults = useQueries({
    queries: (queues ?? []).map((queue) => ({
      queryKey: ['printerStatus', queue.printer_id],
      queryFn: ({ signal }: { signal: AbortSignal }) => api.getPrinterStatus(queue.printer_id, signal),
      refetchInterval: (query: Parameters<typeof farmStatusPollInterval>[1]) => farmStatusPollInterval(5000, query),
    })),
  });
  const statusStamp = statusResults.map((result) => result.dataUpdatedAt).join(',');
  const demoQueue = useDemoQueue(demo, queues);
  const demoState = demo ? demoQueue.state : null;
  const statuses = useMemo(() => {
    const map = new Map<number, PrinterStatus>();
    (queues ?? []).forEach((queue, index) => {
      const data = statusResults[index]?.data;
      // The demo's running prints and offline printer lie over the real status.
      const overlay = demoState?.statuses[queue.printer_id];
      if (data || overlay) map.set(queue.printer_id, { ...data, ...overlay } as PrinterStatus);
    });
    return map;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queues, statusStamp, demoState]);

  const pending = demo ? demoState?.pending : realPending;
  const printing = demo ? demoState?.printing : realPrinting;
  const autoItems = demo ? demoState?.auto : realAutoItems;
  const actions = demo ? demoQueue.actions : realActions;
  const demoRefused = () => showToast(t('queueNew.demo.blocked'), 'info');

  // A queue's badge is the farm's own record of its printer; in the demo it follows the made-up print instead.
  const shownQueues = useMemo(() => (!demo || !queues ? queues : queues.map((queue): PrinterQueue => {
    const run = demoState?.printing.some((row) => row.printer_id === queue.printer_id);
    const paused = demoState?.statuses[queue.printer_id]?.state === 'PAUSE';
    return { ...queue, status: run ? (paused ? 'paused' : 'printing') : 'idle' };
  })), [demo, queues, demoState]);

  const model = useMemo(() => buildQueueModel({
    queues: shownQueues ?? [],
    pending: pending ?? [],
    printing: printing ?? [],
    // A real farm's failed jobs stay in each printer's «Problems» block; the demo shows its own inline.
    failed: demo ? demoState?.failed ?? [] : [],
    autoItems: autoItems ?? [],
    statuses,
    shortestFirst,
    groupBatches,
    now,
  }), [shownQueues, pending, printing, demo, demoState?.failed, autoItems, statuses, shortestFirst, groupBatches, now]);

  const totalRows = model.rowByKey.size;
  const activeCount = model.active.length;
  const canUpdate = hasPermission('queue:update_all');
  const canDelete = hasPermission('queue:delete_all');
  const canSelect = canUpdate || canDelete;
  const canDrag = (lane: Lane) => lane === 'auto' ? hasPermission('queue:reorder') && !shortestFirst : canUpdate;

  // ---- selection ----
  const [selected, setSelected] = useState<Set<string>>(new Set());
  useEffect(() => {
    // Rows that left the queue leave the selection.
    setSelected((prev) => {
      const next = new Set([...prev].filter((key) => model.rowByKey.has(key)));
      return next.size === prev.size ? prev : next;
    });
  }, [model]);
  const isSelected = (row: Row) => selected.has(row.key);
  const toggleRows = (rows: Row[]) => setSelected((prev) => {
    const next = new Set(prev);
    const all = rows.every((row) => next.has(row.key));
    for (const row of rows) {
      if (all) next.delete(row.key);
      else next.add(row.key);
    }
    return next;
  });
  const allSelected = totalRows > 0 && selected.size === totalRows;
  const selectedRows = [...selected].map((key) => model.rowByKey.get(key)).filter((row): row is Row => !!row);
  const selectedLanes = new Set(selectedRows.map((row) => row.lane));
  const groupable = selectedRows.length >= 2 && selectedLanes.size === 1 && selectedRows[0].kind === 'printer';
  const [confirmCancelSelected, setConfirmCancelSelected] = useState(false);
  const cancelSelected = () => {
    for (const row of selectedRows) {
      if (row.kind === 'printer') actions.cancel.mutate(row.item.id);
      else actions.autoCancel.mutate(row.item.id);
    }
    setSelected(new Set());
  };

  // ---- groups ----
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const toggleExpanded = (key: string) => setExpanded((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  });

  // ---- folded sections («By printer») ----
  const isCollapsed = (lane: Lane) => prefs.collapsed.includes(String(lane));
  const toggleCollapsed = (lane: Lane) => {
    const key = String(lane);
    updatePrefs({ collapsed: isCollapsed(lane) ? prefs.collapsed.filter((other) => other !== key) : [...prefs.collapsed, key] });
  };

  // ---- editing ----
  const [editing, setEditing] = useState<PrintQueueItem | null>(null);
  const [editingAuto, setEditingAuto] = useState<{ item: AutoQueueItem; batchCount: number } | null>(null);
  const onEdit = (row: Row) => {
    if (demo) {
      demoRefused();
      return;
    }
    if (row.kind === 'printer') setEditing(row.item);
    else setEditingAuto({ item: row.item, batchCount: 1 });
  };
  const onEditAutoGroup = (head: AutoQueueItem) => {
    if (demo) {
      demoRefused();
      return;
    }
    const batchCount = head.batch_id
      ? (autoItems ?? []).filter((item) => item.batch_id === head.batch_id && item.status === 'pending').length
      : 1;
    setEditingAuto({ item: head, batchCount: Math.max(1, batchCount) });
  };

  const edge = (row: Row) => {
    const lane = model.laneOrder.get(row.lane) ?? [];
    const index = lane.findIndex((other) => other.key === row.key);
    return { isFirst: index <= 0, isLast: index === lane.length - 1 };
  };

  // ---- drag ----
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }));
  const entryByKey = useMemo(() => {
    const map = new Map<string, Entry>();
    for (const section of model.sections) for (const entry of section.entries) map.set(entry.key, entry);
    return map;
  }, [model]);
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    const from = entryByKey.get(String(active.id));
    const to = entryByKey.get(String(over.id));
    if (!from || !to) return;
    if (from.lane !== to.lane) {
      showToast(t('queueNew.dragOtherLane'), 'info');
      return;
    }
    const order = reorderLane(model.laneOrder.get(from.lane) ?? [], entryRows(from), entryRows(to));
    if (!order) return;
    if (from.lane === 'auto') actions.reorderAuto.mutate(order);
    else actions.reorderPrinter.mutate(order);
  };

  const renderEntry = (entry: Entry, showLane: boolean) => (
    <Sortable key={entry.key} id={entry.key} disabled={!canDrag(entry.lane) || actions.busy}>
      {({ drag, frameRef, style }) => entry.kind === 'group' ? (
        <QueueGroupRow
          group={entry}
          actions={actions}
          timeFormat={timeFormat}
          showLane={showLane}
          expanded={expanded.has(entry.key)}
          onToggleExpanded={() => toggleExpanded(entry.key)}
          isSelected={isSelected}
          onToggleSelect={canSelect ? toggleRows : undefined}
          drag={drag}
          frameRef={frameRef}
          style={style}
          edge={edge}
          onEdit={onEdit}
          onEditAutoGroup={onEditAutoGroup}
        />
      ) : (
        <QueueRow
          row={entry}
          actions={actions}
          timeFormat={timeFormat}
          showLane={showLane}
          selected={isSelected(entry)}
          onToggleSelect={canSelect ? () => toggleRows([entry]) : undefined}
          drag={drag}
          frameRef={frameRef}
          style={style}
          {...edge(entry)}
          onEdit={onEdit}
        />
      )}
    </Sortable>
  );

  const renderFinished = (rows: FinishedRow[], showLane: boolean) => rows.map((row) => (
    <FinishedPrintRow key={row.key} row={row} showLane={showLane} />
  ));

  const renderActive = (rows: ActiveRow[], showLane: boolean) => rows.map((row) => (
    <ActivePrintRow key={row.key} row={row} actions={actions} timeFormat={timeFormat} showLane={showLane} />
  ));

  const sortedQueues = useMemo(() => [...(queues ?? [])].sort((a, b) =>
    (a.printer_name ?? '').localeCompare(b.printer_name ?? '', undefined, { numeric: true })), [queues]);
  const timelineItems = useMemo(() => [...(printing ?? []), ...(pending ?? [])], [printing, pending]);

  return (
    <DemoModeContext.Provider value={demo}>
    <FarmQueueScope rows={{ pending, printing, summary: queueSummary.data, summaryError: queueSummary.isError, summaryPending: queueSummary.isPending }}>
      <div className="space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="flex items-center gap-2 text-xl font-semibold text-white">
            <Calendar className="h-5 w-5 text-bambu-green" />
            {t('queueNew.title')}
          </h1>
          <div className="ml-auto flex items-center gap-2">
          <button type="button" onClick={toggleDemo} aria-pressed={demo} title={t('queueNew.demo.toggleHint')}
            className={`flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-xs font-medium ${demo
              ? 'border-purple-400/50 bg-purple-400/15 text-purple-700 dark:text-purple-300'
              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-gray hover:text-white'}`}>
            <FlaskConical className="h-3.5 w-3.5" />
            {t('queueNew.demo.toggle')}
          </button>
          <div className="inline-flex items-center gap-0.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-0.5" role="tablist">
            {VIEWS.map(({ id, icon: Icon, label }) => (
              <button key={id} type="button" role="tab" aria-selected={view === id} onClick={() => changeView(id)}
                className={`flex items-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium ${view === id ? 'bg-bambu-dark-tertiary text-white' : 'text-bambu-gray hover:text-white'}`}>
                <Icon className="h-3.5 w-3.5" />
                {t(label)}
              </button>
            ))}
          </div>
          </div>
        </div>

        {demo && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-purple-400/40 bg-purple-400/10 px-3 py-2 text-xs text-purple-700 dark:text-purple-300">
            <FlaskConical className="h-4 w-4 shrink-0" />
            <span className="min-w-0 flex-1">{t('queueNew.demo.banner')}</span>
            <button type="button" onClick={demoQueue.regenerate}
              className="flex items-center gap-1 rounded px-2 py-1 font-medium hover:bg-purple-400/15">
              <RefreshCw className="h-3.5 w-3.5" />
              {t('queueNew.demo.regenerate')}
            </button>
          </div>
        )}

        {(isLoading || (demo && !demoState)) && <LoadingBlock label={t('common.loading')} />}

        {!isLoading && !(demo && !demoState) && view === 'timeline' && (
          sortedQueues.length > 0
            ? (
              <QueueTimelineView
                queues={sortedQueues}
                items={timelineItems}
                onEditItem={demo ? demoRefused : setEditing}
                onCancelItem={demo ? (item) => actions.cancel.mutate(item.id) : undefined}
                onCancelBatch={demo ? (batchId, queueId) => actions.cancelBatch.mutate({ batchId, queueId }) : undefined}
              />
            )
            : <p className="py-12 text-center text-bambu-gray">{t('queueNew.empty')}</p>
        )}

        {!isLoading && !(demo && !demoState) && view !== 'timeline' && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm">
                <Clock className="h-4 w-4 text-bambu-gray" />
                <span className="font-medium text-white">{t('queueNew.printingCount', { count: activeCount })}</span>
                <span className="text-bambu-gray">·</span>
                <span className="font-medium text-white">{t('queueNew.inQueue')}</span>
                <span className="text-bambu-gray">({t('queueNew.items', { count: totalRows })})</span>
                <span className="hidden text-xs text-bambu-gray md:inline">· {t('queueNew.dragHint')}</span>
              </div>
              {canSelect && totalRows > 0 && (
                <button type="button" onClick={() => setSelected(allSelected ? new Set() : new Set(model.rowByKey.keys()))}
                  className="flex items-center gap-2 text-xs text-bambu-gray hover:text-white">
                  <SelectionBox checked={allSelected} className="h-4 w-4" />
                  {t('queueNew.selectAll')}
                </button>
              )}
            </div>

            {selected.size > 0 && (
              <SelectionBar
                count={selected.size}
                groupable={groupable && canUpdate}
                canCancel={selectedRows.every((row) => row.kind === 'printer' ? canUpdate : canDelete)}
                busy={actions.busy}
                onGroup={() => {
                  actions.group.mutate(selectedRows.map((row) => row.item.id));
                  setSelected(new Set());
                }}
                onCancel={() => setConfirmCancelSelected(true)}
                onClear={() => setSelected(new Set())}
              />
            )}

            {view === 'list' && totalRows === 0 && activeCount === 0 && model.failed.length === 0 && model.finished.length === 0 ? (
              <p className="py-12 text-center text-bambu-gray">{t('queueNew.empty')}</p>
            ) : (
              <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
                {view === 'list' ? (
                  <div className="space-y-2">
                    {renderFinished(model.finished, true)}
                    {renderActive(model.active, true)}
                    <SortableContext items={model.list.map((entry) => entry.key)} strategy={verticalListSortingStrategy}>
                      {model.printerList.map((entry) => renderEntry(entry, true))}
                      <FailedEntries entries={model.failed} actions={actions} timeFormat={timeFormat} showLane />
                      {model.autoList.map((entry) => renderEntry(entry, true))}
                    </SortableContext>
                  </div>
                ) : (
                  <div className="space-y-4">
                    {model.sections.map((section) => {
                      const body = (
                        <>
                          {renderFinished(section.finished, false)}
                          {renderActive(section.active, false)}
                          <SortableContext items={section.entries.map((entry) => entry.key)} strategy={verticalListSortingStrategy}>
                            {section.entries.map((entry) => renderEntry(entry, false))}
                          </SortableContext>
                          <FailedEntries entries={section.failed} actions={actions} timeFormat={timeFormat} showLane={false} />
                        </>
                      );
                      const fold = { collapsed: isCollapsed(section.lane), onToggleCollapsed: () => toggleCollapsed(section.lane) };
                      return section.queue ? (
                        <PrinterSection key={section.lane} section={section} queue={section.queue}
                          status={statuses.get(section.queue.printer_id)} now={now} {...fold}>
                          {body}
                        </PrinterSection>
                      ) : (
                        <AutoSection key="auto" section={section} now={now} shortestFirst={shortestFirst} {...fold}>{body}</AutoSection>
                      );
                    })}
                  </div>
                )}
              </DndContext>
            )}
          </>
        )}

        {confirmCancelSelected && (
          <ConfirmModal
            title={t('queueNew.selection.cancelTitle')}
            message={t('queueNew.selection.cancelMessage', { count: selectedRows.length })}
            confirmText={t('queueNew.selection.cancel')}
            variant="danger"
            onConfirm={() => {
              setConfirmCancelSelected(false);
              cancelSelected();
            }}
            onCancel={() => setConfirmCancelSelected(false)}
          />
        )}

        {editing && (
          <PrintModal
            mode="edit-queue-item"
            archiveId={editing.archive_id ?? undefined}
            libraryFileId={editing.library_file_id ?? undefined}
            archiveName={editing.archive_name || editing.library_file_name || `#${editing.id}`}
            queueItem={editing}
            onClose={() => setEditing(null)}
          />
        )}
        {editingAuto && (
          <PrintModal
            mode="edit-auto-item"
            archiveId={editingAuto.item.archive_id ?? undefined}
            libraryFileId={editingAuto.item.library_file_id ?? undefined}
            archiveName={editingAuto.item.archive_name || editingAuto.item.library_file_name || `#${editingAuto.item.id}`}
            autoQueueItem={editingAuto.item}
            autoQueueBatchCount={editingAuto.batchCount}
            onClose={() => setEditingAuto(null)}
            onSuccess={() => setEditingAuto(null)}
          />
        )}
      </div>
    </FarmQueueScope>
    </DemoModeContext.Provider>
  );
}

function SelectionBar({ count, groupable, canCancel, busy, onGroup, onCancel, onClear }: {
  count: number;
  groupable: boolean;
  canCancel: boolean;
  busy: boolean;
  onGroup: () => void;
  onCancel: () => void;
  onClear: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="sticky top-[var(--app-top,0px)] z-20 flex flex-wrap items-center gap-2 rounded-lg border border-bambu-green/40 bg-bambu-dark-secondary px-3 py-2 text-xs shadow-lg">
      <span className="font-medium text-white">{t('queueNew.selection.count', { count })}</span>
      <button type="button" disabled={!groupable || busy} onClick={onGroup}
        title={groupable ? undefined : t('queueNew.selection.groupOneQueue')}
        className="inline-flex items-center gap-1 rounded px-2 py-1 text-white hover:bg-bambu-dark-tertiary disabled:opacity-40">
        <GroupIcon className="h-3.5 w-3.5" />
        {t('queueNew.selection.group')}
      </button>
      <button type="button" disabled={!canCancel || busy} onClick={onCancel}
        className="inline-flex items-center gap-1 rounded px-2 py-1 text-red-700 hover:bg-red-500/10 disabled:opacity-40 dark:text-red-400">
        <X className="h-3.5 w-3.5" />
        {t('queueNew.selection.cancel')}
      </button>
      <button type="button" onClick={onClear} className="ml-auto rounded px-2 py-1 text-bambu-gray hover:text-white">
        {t('queueNew.selection.clear')}
      </button>
    </div>
  );
}
