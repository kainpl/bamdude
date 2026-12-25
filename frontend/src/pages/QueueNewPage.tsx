import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { DndContext, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core';
import { SortableContext, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { Activity, Calendar, Copy, FileText, Group as GroupIcon, List, ListChecks, Printer, Snail, Tag, X } from 'lucide-react';
import { api } from '../api/client';
import type { AutoQueueItem, PrinterQueue, PrinterStatus, PrintQueueItem, QueueTodoEntry } from '../api/client';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay, farmStatusPollInterval } from '../api/farmReadBudget';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { keepsOrderOnCopy } from '../utils/workshopRights';
import { FarmQueueScope } from '../hooks/FarmQueueScope';
import { useMountedPrinterPriority } from '../hooks/useMountedPrinterPriority';
import { aBoolean, aStringList, oneOf, usePersistedPrefs, type PrefsSchema } from '../hooks/usePersistedPrefs';
import { useIssueQueueItems, usePendingQueueItems, usePrintingQueueItems } from '../hooks/useQueueItems';
import { comparePrinterNames } from '../utils/printerLabel';
import type { TimeFormat } from '../utils/date';
import { ConfirmModal } from '../components/ConfirmModal';
import { LoadingBlock } from '../components/LoadingBlock';
import { PrintModal } from '../components/PrintModal';
import { QueueTimeline } from '../components/QueueNew/QueueTimeline';
import { StaggerBanner } from '../components/Queue/StaggerBanner';
import { ListViewToggle } from '../components/ListViewToggle';
import { QueueTodoList } from '../components/QueueTodoList';
import { PlateChangerHolds } from '../components/PlateChangerHold';
import { useQueueTodo } from '../hooks/useQueueTodo';

import { OpenMonitorButton } from '../features/monitor/OpenMonitorButton';
import { useMonitorTarget } from '../features/monitor/useMonitorTarget';
import { Button } from '../components/Button';
import { WindowVirtualGrid } from '../components/WindowVirtualGrid';
import { staggerBannerShown, useStaggerState } from '../components/Queue/staggerState';
import { QueueStatsBar } from '../components/Queue/QueueStatsBar';
import { ConveyorSummary } from '../components/QueueNew/ConveyorSummary';
import { ActivePrintRow } from '../components/QueueNew/ActivePrintRow';
import { FailedEntries } from '../components/QueueNew/FailedQueueRow';
import { QueueIssueActions } from '../components/QueueNew/QueueIssueActions';
import { QueueGroupRow } from '../components/QueueNew/QueueGroupRow';
import { AutoSection, PrinterSection } from '../components/QueueNew/QueueSections';
import { QueueRow, type DragHandle } from '../components/QueueNew/QueueRow';
import { buildQueueModel, entryRows, reorderLane, type ActiveRow, type Entry, type FailedEntry, type FinishedRow, type Lane, type Row, type Section } from '../components/QueueNew/model';
import { QueueToolbar } from '../components/Queue/QueueToolbar';
import { QUEUE_SORT_OPTIONS, sortQueues, type QueueSortOption } from '../utils/queueOrder';
import { forecastById } from '../utils/etaSort';
import { buildLocationIndex } from '../utils/locationTree';
import { compareLocationNames } from '../utils/locationOrder';
import { groupByLocation } from '../utils/locationGroups';
import { FinishedPrintRow } from '../components/QueueNew/FinishedPrintRow';
import { LabelSelectionModal } from '../components/QueueNew/LabelSelectionModal';
import { useQueueActions } from '../components/QueueNew/useQueueActions';
import { rowName } from '../components/QueueNew/format';

type View = 'list' | 'printer' | 'timeline' | 'todo';
/** The views a viewer's choice is kept for: «To do» is empty again once its work is done, so it is never restored. */
type KeptView = Exclude<View, 'todo'>;
const VIEWS: { id: View; icon: typeof List; label: string }[] = [
  { id: 'list', icon: List, label: 'queueNew.view.list' },
  { id: 'printer', icon: Printer, label: 'queueNew.view.byPrinter' },
  { id: 'timeline', icon: Activity, label: 'queueNew.view.timeline' },
  // What the waiting queues need a person for (upstream #3615, G02 N15); a link may name it (?view=todo).
  { id: 'todo', icon: ListChecks, label: 'queueTodo.title' },
];
const parseView = oneOf<View>(['list', 'printer', 'timeline', 'todo']);
const parseKeptView = oneOf<KeptView>(['list', 'printer', 'timeline']);

/** A link into the AutoQueue: `#auto-queue` (the section) or `#auto-job-N` (a job, as a returned job names it). */
const isAutoAnchor = (hash: string) => hash === '#auto-queue' || hash.startsWith('#auto-job-');
const anchoredAutoJob = (hash: string) => {
  const id = Number(hash.slice('#auto-job-'.length));
  return hash.startsWith('#auto-job-') && Number.isSafeInteger(id) && id > 0 ? id : null;
};

/**
 * One piece of a long page, drawn by the window-scrolled list: a row of «List», a printer's card or a heading
 * of «By printer». A farm of a hundred printers keeps only what is on screen mounted.
 */
interface Block {
  key: string;
  /** The AutoQueue jobs this piece draws, for a link to one of them. */
  autoJobs?: number[];
  render: () => ReactNode;
}

/**
 * How this viewer last left the page, kept as one object: a new display option is one more field
 * here, in `PREFS_DEFAULTS` and in `PREFS_SCHEMA` — nothing else reads or writes the storage.
 */
interface QueuePagePrefs extends Record<string, unknown> {
  view: KeptView;
  /** The sections «By printer» shows folded to their header: a printer queue's id, or `auto`. */
  collapsed: string[];
  conveyorOpen: string[];
  /** The timeline draws the AutoQueue's forecast bars. */
  timelineAuto: boolean;
  /** The toolbar's filters, as the old page had them: they pick the printers «List» and «By printer» show. */
  search: string;
  /** What the search text looks through: the printers (name, model, location) or the jobs (by name). */
  searchMode: SearchMode;
  statusFilter: StatusFilter;
  /** A location's id (with everything beneath it), or `all`. */
  locationFilter: string;
  hideOffline: boolean;
  /** Each view keeps its own order: the list starts by expected start, the cards by printer name. */
  listSort: ListSort;
  listSortAsc: boolean;
  printerSort: QueueSortOption;
  printerSortAsc: boolean;
}
type StatusFilter = 'all' | 'printing' | 'paused' | 'idle' | 'error';
type SearchMode = 'printers' | 'jobs';
/** The list's own order — by expected start — or one of the printers' orders. */
type ListSort = 'start' | QueueSortOption;
const QUEUE_PREFS_KEY = 'queueNewPrefs';
const PREFS_DEFAULTS: QueuePagePrefs = {
  view: 'list', collapsed: [], conveyorOpen: [], timelineAuto: true,
  search: '', searchMode: 'printers', statusFilter: 'all', locationFilter: 'all', hideOffline: false,
  listSort: 'start', listSortAsc: true, printerSort: 'name', printerSortAsc: true,
};
const PREFS_SCHEMA: PrefsSchema<QueuePagePrefs> = {
  view: parseKeptView, collapsed: aStringList, conveyorOpen: aStringList, timelineAuto: aBoolean,
  search: (raw) => (typeof raw === 'string' ? raw : undefined),
  searchMode: oneOf<SearchMode>(['printers', 'jobs']),
  statusFilter: oneOf<StatusFilter>(['all', 'printing', 'paused', 'idle', 'error']),
  locationFilter: (raw) => (typeof raw === 'string' && (raw === 'all' || Number.isFinite(Number(raw))) ? raw : undefined),
  hideOffline: aBoolean,
  listSort: oneOf<ListSort>(['start', ...QUEUE_SORT_OPTIONS]),
  listSortAsc: aBoolean,
  printerSort: oneOf<QueueSortOption>(QUEUE_SORT_OPTIONS),
  printerSortAsc: aBoolean,
};

/** Measured after mounting; the estimates only size what is not on screen yet. */
const LIST_ROW_ESTIMATE = 64;
const SECTION_ESTIMATE = 220;
/** Below these a view is drawn whole: a small farm keeps plain document flow (and the browser's own find). */
const LIST_VIRTUALIZE_AFTER = 80;
const SECTIONS_VIRTUALIZE_AFTER = 18;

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
  const actions = useQueueActions();
  // The monitor's «Open queue» names one printer (`?monitorPrinter=`): only its queue is shown until cleared.
  const [monitorTarget, clearMonitorTarget] = useMonitorTarget();

  const [prefs, updatePrefs] = usePersistedPrefs(QUEUE_PREFS_KEY, PREFS_DEFAULTS, PREFS_SCHEMA);

  // A link may name the view (?view=); otherwise the one this viewer last chose — but a link to an AutoQueue
  // job (`#auto-job-N`, a returned job's «see it in the AutoQueue») never lands on the timeline, which has no rows.
  const [view, setView] = useState<View>(() => parseView(searchParams.get('view'))
    ?? (isAutoAnchor(hash) && prefs.view === 'timeline' ? 'printer' : prefs.view));
  // A link followed while the page is open (the «To do» panel's «Open queue») names a view too: the page goes
  // there, instead of writing its own view back over the link.
  const urlView = parseView(searchParams.get('view'));
  const lastUrlView = useRef(urlView);
  useEffect(() => {
    if (urlView !== lastUrlView.current) {
      lastUrlView.current = urlView;
      if (urlView && urlView !== view) {
        setView(urlView);
        return;
      }
    }
    if (searchParams.get('view') === view) return;
    const next = new URLSearchParams(searchParams);
    next.set('view', view);
    navigate({ search: next.toString(), hash }, { replace: true });
  }, [view, urlView, searchParams, hash, navigate]);
  const changeView = (next: View) => {
    setView(next);
    if (next !== 'todo') updatePrefs({ view: next });
  };
  const { data: todo, isLoading: todoLoading, isError: todoFailed } = useQueueTodo();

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
  const { data: pending } = usePendingQueueItems();
  const { data: printing } = usePrintingQueueItems();
  const { data: failed } = useIssueQueueItems();
  const { data: autoItems, isError: autoListFailed } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['auto-queue', 'pending,failed'],
    queryFn: ({ signal }) => farmRead('auto-queue-pending-failed', signal,
      owned => api.getAutoQueue('pending,failed', undefined, { signal: owned })),
    refetchInterval: query => farmPollInterval(15_000, query),
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, staleTime: 60_000 });
  // Shortest job first is a farm setting.
  const shortestFirst = settings?.queue_shortest_first === true;
  const queryClient = useQueryClient();
  const shortestFirstMutation = useMutation({
    mutationFn: (enabled: boolean) => api.updateSettings({ queue_shortest_first: enabled }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['ui-preferences'] });
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['queue-timeline'] });
      queryClient.invalidateQueries({ queryKey: ['queue-forecast'] });
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const canChangeShortestFirst = hasPermission('settings:update');
  const toggleShortestFirst = () => shortestFirstMutation.mutate(!shortestFirst);
  // The farm's «Group batches» (on unless switched off): off, every copy is its own row and moves alone.
  const conveyor = view === 'printer' && settings?.queue_printer_view === 'conveyor';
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
  const statuses = useMemo(() => {
    const map = new Map<number, PrinterStatus>();
    (queues ?? []).forEach((queue, index) => {
      const data = statusResults[index]?.data;
      if (data) map.set(queue.printer_id, data);
    });
    return map;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queues, statusStamp]);

  // Not read yet, or not readable: never drawn as an empty AutoQueue.
  const autoListState = autoItems ? 'ready' : autoListFailed ? 'unavailable' : 'loading';

  // The server's «free at», refreshed here; the stats bar observes the same query.
  const { data: farmForecast, isError: forecastFailed } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queue-forecast'],
    queryFn: ({ signal }) => farmRead('queue-forecast', signal, owned => api.getQueueForecast(owned)),
    refetchInterval: query => farmPollInterval(30_000, query),
    retry: farmReadRetry,
    retryDelay: farmReadRetryDelay,
  });

  // ---- the toolbar: which printers «List» and «By printer» show, and in what order ----
  // The filters pick printers, as on the old page; the AutoQueue is nobody's printer and stays, last.
  const { data: locationRows } = useQuery({ queryKey: ['printer-locations'], queryFn: api.getPrinterLocations });
  const locationIndex = useMemo(() => buildLocationIndex(locationRows?.locations ?? []), [locationRows]);
  const availableLocations = useMemo(
    () => [...(locationRows?.locations ?? [])]
      .sort((a, b) => compareLocationNames(a.path, b.path))
      .map((row) => ({ id: row.id, label: row.name, depth: row.depth, path: row.path })),
    [locationRows],
  );
  const filtering = view !== 'timeline' && view !== 'todo';
  const filteredQueues = useMemo(() => {
    const all = queues ?? [];
    if (monitorTarget) return all.filter((queue) => queue.printer_id === monitorTarget);
    if (!filtering) return all;
    const term = prefs.searchMode === 'printers' ? prefs.search.trim().toLowerCase() : '';
    // Until the locations are read, a chosen one cannot be resolved: nothing is hidden for it.
    const wanted = prefs.locationFilter !== 'all' && locationRows ? locationIndex.descendantsOf(Number(prefs.locationFilter)) : null;
    return all.filter((queue) => {
      if (prefs.statusFilter !== 'all' && queue.status !== prefs.statusFilter) return false;
      if (wanted && (!queue.printer_location || !wanted.has(queue.printer_location.id))) return false;
      if (term && ![queue.printer_name, queue.printer_model, queue.printer_location?.name]
        .some((text) => (text ?? '').toLowerCase().includes(term))) return false;
      if (prefs.hideOffline && !statuses.get(queue.printer_id)?.connected) return false;
      return true;
    });
  }, [queues, monitorTarget, filtering, prefs.search, prefs.searchMode, prefs.statusFilter, prefs.locationFilter, prefs.hideOffline, locationRows, locationIndex, statuses]);
  const filtersActive = monitorTarget !== null || (filtering && (prefs.search.trim() !== '' || prefs.statusFilter !== 'all'
    || prefs.locationFilter !== 'all' || prefs.hideOffline));
  const sortKey: ListSort = view === 'list' ? prefs.listSort : prefs.printerSort;
  const sortAsc = view === 'list' ? prefs.listSortAsc : prefs.printerSortAsc;
  // «Expected start» is the list's own order; every other is an order of the printers.
  const printerSort = view === 'timeline' || sortKey === 'start' ? null : sortKey;
  const runouts = useMemo(() => {
    const byPrinter = new Map<number, QueueTodoEntry>();
    if (!todoFailed && conveyor) {
      for (const group of todo?.groups ?? []) {
        const entry = group.entries.find(row => row.kind === 'filament_runout');
        if (entry && group.printer_id != null) byPrinter.set(group.printer_id, entry);
      }
    }
    return byPrinter;
  }, [todo, todoFailed, conveyor]);
  const forecastRows = useMemo(() => forecastById(farmForecast), [farmForecast]);
  const orderedQueues = useMemo(() => (printerSort
    ? sortQueues(filteredQueues, printerSort, sortAsc, {
      statusOf: (printerId) => statuses.get(printerId),
      forecastOf: (printerId) => forecastRows.get(printerId),
    })
    : filteredQueues), [filteredQueues, printerSort, sortAsc, statuses, forecastRows]);
  const changeSort = (next: ListSort) => updatePrefs(view === 'list'
    ? { listSort: next }
    : { printerSort: next === 'start' ? 'name' : next });
  const toggleSortDirection = () => updatePrefs(view === 'list' ? { listSortAsc: !sortAsc } : { printerSortAsc: !sortAsc });

  const model = useMemo(() => buildQueueModel({
    queues: orderedQueues,
    pending: pending ?? [],
    printing: printing ?? [],
    failed: failed ?? [],
    autoItems: autoItems ?? [],
    statuses,
    shortestFirst,
    groupBatches,
    ordered: printerSort !== null,
    now,
  }), [orderedQueues, pending, printing, failed, autoItems, statuses, shortestFirst, groupBatches, printerSort, now]);

  // ---- the job search: the rows whose job is named or labelled so, the AutoQueue's too ----
  const jobTerm = filtering && prefs.searchMode === 'jobs' ? prefs.search.trim().toLowerCase() : '';
  const jobMatch = useMemo(() => {
    if (!jobTerm) return null;
    const named = (...names: (string | null | undefined)[]) => names.some((name) => (name ?? '').toLowerCase().includes(jobTerm));
    return {
      // A batch is found whole when any of its copies is.
      entry: (entry: Entry) => entryRows(entry).some((row) => named(rowName(row.item), row.item.label)),
      active: (row: ActiveRow) => named(row.status?.subtask_name, row.status?.current_print, rowName(row.item), row.item.label),
      finished: (row: FinishedRow) => named(row.status.subtask_name, row.status.current_print),
      failed: (entry: FailedEntry) => (entry.kind === 'failedGroup' ? entry.rows : [entry]).some((row) => named(rowName(row.item), row.item.label)),
    };
  }, [jobTerm]);
  const autoListShown = useMemo(() => (jobMatch ? model.autoList.filter(jobMatch.entry) : model.autoList), [model.autoList, jobMatch]);
  const failedShown = useMemo(() => (jobMatch ? model.failed.filter(jobMatch.failed) : model.failed), [model.failed, jobMatch]);
  // «By printer» under a job search: each card keeps only what matches; a card with nothing is left out.
  // The AutoQueue's card stays, last, as always.
  const shownSections = useMemo(() => {
    if (!jobMatch) return model.sections;
    return model.sections.flatMap((section): Section[] => {
      const shown = {
        ...section,
        finished: section.finished.filter(jobMatch.finished),
        active: section.active.filter(jobMatch.active),
        failed: section.failed.filter(jobMatch.failed),
        entries: section.entries.filter(jobMatch.entry),
      };
      const empty = shown.finished.length + shown.active.length + shown.failed.length + shown.entries.length === 0;
      return section.queue && empty ? [] : [shown];
    });
  }, [model.sections, jobMatch]);

  // The list: by expected start (its own order, either way), or printer by printer in the chosen
  // order — each printer's rows still in the order its queue keeps them.
  const listReversed = view === 'list' && sortKey === 'start' && !sortAsc;
  const byPrinterRank = useMemo(() => {
    const rank = new Map(orderedQueues.map((queue, index) => [queue.id, index]));
    const of = (lane: Lane) => (typeof lane === 'number' ? rank.get(lane) ?? Number.POSITIVE_INFINITY : Number.POSITIVE_INFINITY);
    return <T,>(items: T[], laneOf: (item: T) => Lane) => [...items].sort((a, b) => of(laneOf(a)) - of(laneOf(b)));
  }, [orderedQueues]);
  const listPrinterEntries = useMemo(() => {
    const entries = jobMatch ? model.printerList.filter(jobMatch.entry) : model.printerList;
    if (printerSort) return byPrinterRank(entries, (entry) => entryRows(entry)[0].lane);
    return listReversed ? [...entries].reverse() : entries;
  }, [model.printerList, jobMatch, printerSort, listReversed, byPrinterRank]);
  const listActive = useMemo(() => {
    const rows = jobMatch ? model.active.filter(jobMatch.active) : model.active;
    return printerSort ? byPrinterRank(rows, (row) => row.lane) : rows;
  }, [model.active, jobMatch, printerSort, byPrinterRank]);
  const listFinished = useMemo(() => {
    const rows = jobMatch ? model.finished.filter(jobMatch.finished) : model.finished;
    return printerSort ? byPrinterRank(rows, (row) => row.lane) : rows;
  }, [model.finished, jobMatch, printerSort, byPrinterRank]);
  const nothingFound = jobMatch !== null && listPrinterEntries.length + listActive.length + listFinished.length
    + failedShown.length + autoListShown.length === 0;

  // «By printer», sorted by location or tag: a heading per place or tag, as on the old page. A printer
  // with several tags stands under its first one — a section is drawn once.
  const sectionGroups = useMemo(() => {
    if (view !== 'printer' || (printerSort !== 'location' && printerSort !== 'tag')) return null;
    const printerSections = shownSections.filter((section) => section.queue);
    const firstTag = (queue: PrinterQueue) => [...(queue.printer_tags ?? [])].sort((a, b) => a.name.localeCompare(b.name))[0];
    const groups: { key: string; label: string; color: string | null; queueIds: Set<number> }[] = printerSort === 'location'
      ? groupByLocation(orderedQueues, (queue) => queue.printer_location, t('queueCard.ungrouped')).map((group) => ({
        key: `location:${group.locationId ?? 'none'}`, label: group.label, color: null, queueIds: new Set(group.items.map((queue) => queue.id)),
      }))
      : [];
    if (printerSort === 'tag') {
      for (const queue of orderedQueues) {
        const tag = firstTag(queue);
        const key = `tag:${tag?.id ?? 'none'}`;
        let group = groups.find((other) => other.key === key);
        if (!group) {
          group = { key, label: tag?.name ?? t('printers.noTag'), color: tag?.color ?? null, queueIds: new Set() };
          groups.push(group);
        }
        group.queueIds.add(queue.id);
      }
    }
    return groups.map((group) => ({
      ...group,
      sections: printerSections.filter((section) => group.queueIds.has(section.lane as number)),
    })).filter((group) => group.sections.length > 0);
  }, [view, printerSort, shownSections, orderedQueues, t]);

  const totalRows = model.rowByKey.size;
  const activeCount = model.active.length;
  const canUpdate = hasPermission('queue:update_all');
  const canDelete = hasPermission('queue:delete_all');
  const canSelect = canUpdate || canDelete;
  // A drop lands by the queue's own order: not while the list reads backwards or the job search hides rows.
  const canDrag = (lane: Lane) => !jobTerm && (lane === 'auto' ? hasPermission('queue:reorder') && !shortestFirst : canUpdate && !listReversed);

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
  // Each job is copied into its own queue, in its queue's order, with its order where the person may keep it.
  const canClone = hasPermission('queue:create');
  const cloneSelected = () => {
    actions.cloneSelected.mutate([...selectedRows]
      .sort((a, b) => (a.item.position ?? 0) - (b.item.position ?? 0))
      .map((row) => ({
        kind: row.kind,
        id: row.item.id,
        keepOrder: row.kind === 'printer'
          ? keepsOrderOnCopy(row.item.project_id, hasPermission, (row.item.project_status ?? 'active') === 'active')
          : keepsOrderOnCopy(row.item.project_id, hasPermission),
      })));
    setSelected(new Set());
  };
  // One label for every selected job, or none: the printer rows in one bulk edit, the AutoQueue's one by one.
  const [labelSelectedOpen, setLabelSelectedOpen] = useState(false);
  const labelSelected = (label: string | null) => {
    actions.labelSelected.mutate({
      printerIds: selectedRows.filter((row) => row.kind === 'printer').map((row) => row.item.id),
      autoIds: selectedRows.filter((row) => row.kind === 'auto').map((row) => row.item.id),
      label,
    }, {
      onSuccess: () => {
        setLabelSelectedOpen(false);
        setSelected(new Set());
      },
    });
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
  const isCollapsed = (lane: Lane) => conveyor && lane !== 'auto'
    ? !prefs.conveyorOpen.includes(String(lane))
    : prefs.collapsed.includes(String(lane));
  const toggleCollapsed = (lane: Lane) => {
    const key = String(lane);
    if (conveyor && lane !== 'auto') {
      updatePrefs({ conveyorOpen: isCollapsed(lane)
        ? [...prefs.conveyorOpen, key] : prefs.conveyorOpen.filter((other) => other !== key) });
      return;
    }
    updatePrefs({ collapsed: isCollapsed(lane) ? prefs.collapsed.filter((other) => other !== key) : [...prefs.collapsed, key] });
  };

  // ---- editing ----
  const [editing, setEditing] = useState<PrintQueueItem | null>(null);
  const [editingAuto, setEditingAuto] = useState<{ item: AutoQueueItem; batchCount: number } | null>(null);
  const onEdit = (row: Row) => {
    if (row.kind === 'printer') setEditing(row.item);
    else setEditingAuto({ item: row.item, batchCount: 1 });
  };
  const onEditAutoGroup = (head: AutoQueueItem) => {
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

  // One printer's card, or the AutoQueue's — always the last.
  const renderSection = (section: Section) => {
    const body = (
      <>
        {renderFinished(section.finished, false)}
        {renderActive(section.active, false)}
        <SortableContext items={section.entries.map((entry) => entry.key)} strategy={verticalListSortingStrategy}>
          {section.entries.map((entry) => renderEntry(entry, false))}
        </SortableContext>
        {section.queue && <QueueIssueActions queue={section.queue} entries={section.failed} />}
        <FailedEntries entries={section.failed} actions={actions} timeFormat={timeFormat} showLane={false} />
      </>
    );
    const fold = { collapsed: isCollapsed(section.lane), onToggleCollapsed: () => toggleCollapsed(section.lane) };
    return section.queue ? (
      <PrinterSection key={section.lane} section={section} queue={section.queue}
        status={statuses.get(section.queue.printer_id)} now={now} {...fold}
        conveyor={conveyor
          ? <ConveyorSummary section={section} actions={actions} timeFormat={timeFormat}
              forecast={forecastFailed ? undefined : forecastRows.get(section.queue.printer_id)}
              runout={runouts.get(section.queue.printer_id)}
              onExpand={fold.onToggleCollapsed} filtered={!!jobTerm} />
          : undefined}>
        {body}
      </PrinterSection>
    ) : (
      <AutoSection key="auto" section={section} now={now} shortestFirst={shortestFirst} listState={autoListState} {...fold}>{body}</AutoSection>
    );
  };

  // ---- the two long views, as blocks of the virtual list ----
  const listBlocks: Block[] = view !== 'list' ? [] : [
    ...listFinished.map((row): Block => ({ key: row.key, render: () => <FinishedPrintRow row={row} showLane /> })),
    ...listActive.map((row): Block => ({
      key: row.key, render: () => <ActivePrintRow row={row} actions={actions} timeFormat={timeFormat} showLane />,
    })),
    ...listPrinterEntries.map((entry): Block => ({ key: entry.key, render: () => renderEntry(entry, true) })),
    ...failedShown.map((entry): Block => ({
      key: entry.key, render: () => <FailedEntries entries={[entry]} actions={actions} timeFormat={timeFormat} showLane />,
    })),
    ...autoListShown.map((entry): Block => ({
      key: entry.key, autoJobs: entryRows(entry).map((row) => row.item.id), render: () => renderEntry(entry, true),
    })),
  ];
  const sectionBlock = (section: Section): Block => ({
    key: `section:${section.lane}`,
    autoJobs: section.queue ? undefined : section.entries.flatMap((entry) => entryRows(entry).map((row) => row.item.id)),
    render: () => renderSection(section),
  });
  const printerBlocks: Block[] = view !== 'printer' ? [] : sectionGroups
    ? [
      ...sectionGroups.flatMap((group): Block[] => [
        {
          key: `group:${group.key}`,
          render: () => (
            <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold text-white" data-testid={`queue-group-${group.key}`}
              data-hint={printerSort === 'tag' ? t('printers.tagGroupHint') : undefined}>
              <span className="h-2 w-2 rounded-full bg-bambu-green" style={group.color ? { backgroundColor: group.color } : undefined} />
              {group.label}
              <span className="text-sm font-normal text-bambu-gray">({group.sections.length})</span>
            </h2>
          ),
        },
        ...group.sections.map(sectionBlock),
      ]),
      ...shownSections.filter((section) => !section.queue).map(sectionBlock),
    ]
    : shownSections.map(sectionBlock);

  // Keep the original AutoSection, including its drop target and #auto-job anchors.
  const autoBlock = conveyor ? printerBlocks.find((block) => block.autoJobs !== undefined) : undefined;
  const lanes = conveyor ? printerBlocks.filter((block) => block !== autoBlock) : printerBlocks;

  // ---- a link into the AutoQueue (`#auto-job-N`): once its rows are read, unfold it and bring the job into view ----
  const followedAnchor = useRef<string | null>(null);
  const [anchorTarget, setAnchorTarget] = useState<{ hash: string; block: string | null } | null>(null);
  useEffect(() => {
    if (!isAutoAnchor(hash)) {
      followedAnchor.current = null;
      return;
    }
    if (followedAnchor.current === hash || !autoItems || view === 'timeline' || view === 'todo') return;
    followedAnchor.current = hash;
    if (view === 'printer' && isCollapsed('auto')) toggleCollapsed('auto');
    const job = anchoredAutoJob(hash);
    const blocks = view === 'list' ? listBlocks : printerBlocks;
    const block = blocks.find((candidate) => (job != null && candidate.autoJobs?.includes(job)))
      ?? blocks.find((candidate) => candidate.autoJobs !== undefined);
    setAnchorTarget({ hash, block: block?.key ?? null });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per link, when the AutoQueue's rows are there
  }, [hash, autoItems, view]);
  // «Open queue» of an AutoQueue job in the To do view: the list, scrolled to the AutoQueue -- again on every press.
  const openAutoQueue = () => {
    followedAnchor.current = null;
    updatePrefs({ view: 'list' });
    const next = new URLSearchParams(searchParams);
    next.set('view', 'list');
    navigate({ search: next.toString(), hash: '#auto-queue' });
  };
  // The monitor's one printer (`?monitorPrinter=`) narrows the To do list as it narrows the other views.
  const shownTodo = useMemo(() => {
    if (!todo || !monitorTarget) return todo;
    const groups = todo.groups.filter((group) => group.printer_id === monitorTarget);
    return { ...todo, groups, count: groups.reduce((sum, group) => sum + group.entries.length, 0) };
  }, [todo, monitorTarget]);
  useEffect(() => {
    if (!anchorTarget) return;
    // After the virtual list has mounted the block: the job's own row, its batch, else the AutoQueue itself.
    const frame = window.requestAnimationFrame(() => {
      const job = anchoredAutoJob(anchorTarget.hash);
      const target = (job != null && (document.getElementById(`auto-job-${job}`)
        ?? document.querySelector(`[data-auto-jobs~="${job}"]`))) || document.getElementById('auto-queue');
      target?.scrollIntoView?.({ block: 'center' });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [anchorTarget]);

  const sortedQueues = useMemo(() => (queues ?? [])
    .filter((queue) => !monitorTarget || queue.printer_id === monitorTarget)
    .sort((a, b) => comparePrinterNames(a.printer_name ?? '', b.printer_name ?? '')), [queues, monitorTarget]);
  // The stats tiles sit closer to the stagger strip when it is drawn below them.
  const staggerShown = staggerBannerShown(useStaggerState());
  const timelineItems = useMemo(() => [...(printing ?? []), ...(pending ?? [])], [printing, pending]);

  return (
    <FarmQueueScope rows={{ pending, printing }}>
      <div className={conveyor ? 'space-y-1.5 p-2' : 'space-y-4 p-4'}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="flex items-center gap-3 text-2xl font-bold text-white">
            <Calendar className="h-6 w-6 text-bambu-green" />
            {t('queueNew.title')}
          </h1>
          {monitorTarget && (
            <Button size="sm" variant="outline" onClick={clearMonitorTarget}>{t('monitor.clearTarget', { id: monitorTarget })}</Button>
          )}
          <div className="ml-auto flex items-center gap-2">
          {/* Shortest job first, as upstream's queue page had it: a snail, the term, and the full name on hover. */}
          <button type="button" onClick={toggleShortestFirst} aria-pressed={shortestFirst}
            disabled={!canChangeShortestFirst || shortestFirstMutation.isPending}
            data-hint={t('queueNew.sjf.tooltip')} aria-label={t('queueNew.sjf.tooltip')} data-testid="queue-sjf"
            className={`flex items-center gap-1 rounded-lg border px-2 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${shortestFirst
              ? 'border-bambu-green bg-bambu-green/20 text-bambu-green'
              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-gray hover:border-bambu-gray hover:text-white'}`}>
            <Snail className="h-4 w-4" />
            <span className="hidden sm:inline">{t('queueNew.sjf.label')}</span>
            <span className={`h-1.5 w-1.5 rounded-full ${shortestFirst ? 'bg-bambu-green' : 'bg-bambu-gray'}`} />
          </button>
          {/* The app's one view switch, as on the Printers page. */}
          <ListViewToggle value={view} onChange={changeView}
            options={VIEWS.map(({ id, icon, label }) => id === 'todo'
              // What the waiting queues need a person for, counted as the view lists it.
              ? { value: id, icon, label: t(label), badge: shownTodo?.count ?? 0, badgeLabel: t('queueTodo.badgeLabel', { count: shownTodo?.count ?? 0 }) }
              : { value: id, icon, label: t(label) })} />
          <OpenMonitorButton compact view="queues" sort={view === 'printer' ? prefs.printerSort : undefined} />
          </div>
        </div>

        {filtering && queues && queues.length > 0 && (
          <QueueToolbar<ListSort>
            search={prefs.search}
            onSearchChange={(search) => updatePrefs({ search })}
            searchPlaceholder={prefs.searchMode === 'jobs' ? t('queueNew.search.jobs') : undefined}
            searchMode={(
              <div role="group" aria-label={t('queueNew.search.mode')} className="flex items-center gap-0.5 rounded-md bg-bambu-dark-secondary p-0.5 text-xs">
                {([['printers', Printer, 'queueNew.search.printers'], ['jobs', FileText, 'queueNew.search.jobsMode']] as const).map(([mode, Icon, label]) => (
                  <button key={mode} type="button" aria-pressed={prefs.searchMode === mode} data-hint={t(label)} aria-label={t(label)}
                    onClick={() => updatePrefs({ searchMode: mode })} data-testid={`queue-search-mode-${mode}`}
                    className={`flex h-6 items-center gap-1 rounded px-1.5 font-medium transition-colors ${prefs.searchMode === mode ? 'bg-bambu-dark-tertiary text-white' : 'text-bambu-gray hover:text-white'}`}>
                    <Icon className="h-3.5 w-3.5" />
                    <span className="max-[761px]:hidden">{t(label)}</span>
                  </button>
                ))}
              </div>
            )}
            statusFilter={prefs.statusFilter}
            onStatusFilterChange={(value) => updatePrefs({ statusFilter: value as StatusFilter })}
            locationFilter={prefs.locationFilter}
            onLocationFilterChange={(locationFilter) => updatePrefs({ locationFilter })}
            availableLocations={availableLocations}
            sortBy={sortKey}
            onSortByChange={changeSort}
            sortOptions={[
              ...(view === 'list' ? [{ value: 'start' as const, label: t('queueNew.sort.start') }] : []),
              ...QUEUE_SORT_OPTIONS.map((value) => ({ value, label: t(`printers.sort.${value}`) })),
            ]}
            sortAsc={sortAsc}
            onSortDirectionToggle={toggleSortDirection}
            hideOffline={prefs.hideOffline}
            onHideOfflineToggle={() => updatePrefs({ hideOffline: !prefs.hideOffline })}
          />
        )}

        {/* The farm at a glance: printing, waiting, awaiting routing, time left, the queues stopped and the jobs
            waiting for a person. */}
        {!isLoading && queues && queues.length > 0 && (
          <QueueStatsBar
            className={conveyor ? 'mb-0' : staggerShown ? 'mb-2' : ''}
            queues={queues}
            unassignedCount={(autoItems ?? []).filter((item) => item.status === 'pending').length}
            belowQueues={failed}
            autoFailedCount={autoItems?.filter((item) => item.status === 'failed').length}
          />
        )}

        {/* The staggered start's slots — per phase or room when the farm is split; hidden while it is off. */}
        <StaggerBanner className="" />

        {isLoading && <LoadingBlock label={t('common.loading')} />}

        {!isLoading && view === 'timeline' && (
          sortedQueues.length > 0
            ? (
              <QueueTimeline
                queues={sortedQueues}
                items={timelineItems}
                autoItems={autoItems ?? []}
                autoForecast={prefs.timelineAuto}
                onToggleAutoForecast={() => updatePrefs({ timelineAuto: !prefs.timelineAuto })}
                timeFormat={timeFormat}
                onEditItem={setEditing}
                onCancelItem={(item) => actions.cancel.mutate(item.id)}
                onCancelBatch={(batchId, queueId) => actions.cancelBatch.mutate({ batchId, queueId })}
              />
            )
            : <p className="py-12 text-center text-bambu-gray">{t('queueNew.empty')}</p>
        )}

        {view === 'todo' && (
          todoLoading
            ? <LoadingBlock label={t('common.loading')} />
            : shownTodo && shownTodo.count > 0
              ? <QueueTodoList todo={shownTodo} onOpenQueue={openAutoQueue} />
              : todoFailed
                ? <p className="py-12 text-center text-red-400" role="alert" data-testid="queue-todo-failed">{t('queueTodo.loadFailed')}</p>
                : <p className="py-12 text-center text-bambu-gray" data-testid="queue-todo-empty">{t('queueTodo.empty')}</p>
        )}

        {!isLoading && view !== 'timeline' && view !== 'todo' && (
          <>

            {selected.size > 0 && (
              <SelectionBar
                count={selected.size}
                groupable={groupable && canUpdate}
                canCancel={selectedRows.every((row) => row.kind === 'printer' ? canUpdate : canDelete)}
                canClone={canClone}
                canLabel={canUpdate}
                busy={actions.busy}
                onGroup={() => {
                  actions.group.mutate(selectedRows.map((row) => row.item.id));
                  setSelected(new Set());
                }}
                onCancel={() => setConfirmCancelSelected(true)}
                onClone={cloneSelected}
                onLabel={() => setLabelSelectedOpen(true)}
                onClear={() => setSelected(new Set())}
              />
            )}
            {labelSelectedOpen && (
              <LabelSelectionModal count={selectedRows.length} busy={actions.busy}
                onApply={labelSelected} onClose={() => setLabelSelectedOpen(false)} />
            )}

            {filtersActive && filteredQueues.length === 0 && (
              <p className="py-4 text-center text-sm text-bambu-gray" data-testid="queue-no-printers-match">{t('printers.noSearchResults')}</p>
            )}
            {nothingFound && filteredQueues.length > 0 && (
              <p className="py-4 text-center text-sm text-bambu-gray" data-testid="queue-no-jobs-match">{t('queueNew.search.noJobs')}</p>
            )}

            {/* A printer stands in the list only by its jobs: one waiting for plates with nothing queued is named here. */}
            {view === 'list' && <PlateChangerHolds queues={filteredQueues} />}

            {view === 'list' && totalRows === 0 && activeCount === 0 && model.failed.length === 0 && model.finished.length === 0 ? (
              !filtersActive && <p className="py-12 text-center text-bambu-gray">{t('queueNew.empty')}</p>
            ) : (
              <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
                {view === 'list' ? (
                  <SortableContext items={[...listPrinterEntries, ...autoListShown].map((entry) => entry.key)} strategy={verticalListSortingStrategy}>
                    <WindowVirtualGrid
                      items={listBlocks}
                      columns={1}
                      estimateRowHeight={LIST_ROW_ESTIMATE}
                      rowGap={8}
                      virtualizeAfter={LIST_VIRTUALIZE_AFTER}
                      className="space-y-2"
                      rowClassName=""
                      getItemKey={(block) => block.key}
                      renderItem={(block) => <Fragment key={block.key}>{block.render()}</Fragment>}
                      scrollToKey={anchorTarget?.block}
                      testId="queue-list"
                      debugId="queue-list"
                    />
                  </SortableContext>
                ) : (
                  <div className={conveyor ? 'grid min-w-0 grid-cols-1 items-start gap-2 min-[2200px]:grid-cols-[minmax(0,1fr)_32%]' : 'contents'}
                    data-testid={conveyor ? 'queue-conveyor' : undefined}>
                  {autoBlock && <div className="min-w-0 min-[2200px]:col-start-2 min-[2200px]:row-start-1">{autoBlock.render()}</div>}
                  <div className={conveyor ? 'min-w-0 min-[2200px]:col-start-1 min-[2200px]:row-start-1' : 'contents'}>
                  <WindowVirtualGrid
                    items={lanes}
                    columns={1}
                    estimateRowHeight={conveyor ? 36 : SECTION_ESTIMATE}
                    rowGap={conveyor ? 2 : 16}
                    virtualizeAfter={SECTIONS_VIRTUALIZE_AFTER}
                    className={conveyor ? 'space-y-0.5' : 'space-y-4'}
                    rowClassName=""
                    getItemKey={(block) => block.key}
                    renderItem={(block) => <Fragment key={block.key}>{block.render()}</Fragment>}
                    scrollToKey={anchorTarget?.block}
                    testId="queue-sections"
                    debugId="queue-sections"
                  />
                  </div>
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
  );
}

function SelectionBar({ count, groupable, canCancel, canClone, canLabel, busy, onGroup, onCancel, onClone, onLabel, onClear }: {
  count: number;
  groupable: boolean;
  canCancel: boolean;
  canClone: boolean;
  canLabel: boolean;
  busy: boolean;
  onGroup: () => void;
  onCancel: () => void;
  onClone: () => void;
  onLabel: () => void;
  onClear: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="sticky top-[var(--app-top,0px)] z-20 flex flex-wrap items-center gap-2 rounded-lg border border-bambu-green/40 bg-bambu-dark-secondary px-3 py-2 text-xs shadow-lg">
      <span className="font-medium text-white">{t('queueNew.selection.count', { count })}</span>
      <button type="button" disabled={!groupable || busy} onClick={onGroup}
        data-hint={groupable ? undefined : t('queueNew.selection.groupOneQueue')}
        className="inline-flex items-center gap-1 rounded px-2 py-1 text-white hover:bg-bambu-dark-tertiary disabled:opacity-40">
        <GroupIcon className="h-3.5 w-3.5" />
        {t('queueNew.selection.group')}
      </button>
      {canClone && (
        <button type="button" disabled={busy} onClick={onClone} data-testid="queue-selection-clone"
          className="inline-flex items-center gap-1 rounded px-2 py-1 text-white hover:bg-bambu-dark-tertiary disabled:opacity-40">
          <Copy className="h-3.5 w-3.5" />
          {t('queueNew.selection.clone')}
        </button>
      )}
      {canLabel && (
        <button type="button" disabled={busy} onClick={onLabel} data-testid="queue-selection-label"
          className="inline-flex items-center gap-1 rounded px-2 py-1 text-white hover:bg-bambu-dark-tertiary disabled:opacity-40">
          <Tag className="h-3.5 w-3.5" />
          {t('queueNew.selection.label')}
        </button>
      )}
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
