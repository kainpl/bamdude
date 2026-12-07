import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { DndContext, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core';
import { SortableContext, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { Activity, Calendar, FileText, FlaskConical, Group as GroupIcon, List, Printer, RefreshCw, Snail, X } from 'lucide-react';
import { api } from '../api/client';
import type { AutoQueueItem, PrinterQueue, PrinterStatus, PrintQueueItem } from '../api/client';
import { farmPollInterval, farmQueryResumeOptions, farmRead, farmReadRetry, farmReadRetryDelay, farmStatusPollInterval } from '../api/farmReadBudget';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { FarmQueueScope } from '../hooks/FarmQueueScope';
import { useMountedPrinterPriority } from '../hooks/useMountedPrinterPriority';
import { aBoolean, aStringList, oneOf, usePersistedPrefs, type PrefsSchema } from '../hooks/usePersistedPrefs';
import { useIssueQueueItems, usePendingQueueItems, usePrintingQueueItems } from '../hooks/useQueueItems';
import type { TimeFormat } from '../utils/date';
import { ConfirmModal } from '../components/ConfirmModal';
import { LoadingBlock } from '../components/LoadingBlock';
import { PrintModal } from '../components/PrintModal';
import { QueueTimeline } from '../components/QueueNew/QueueTimeline';
import { StaggerBanner } from '../components/Queue/StaggerBanner';
import { ListViewToggle } from '../components/ListViewToggle';

import { OpenMonitorButton } from '../features/monitor/OpenMonitorButton';
import { useMonitorTarget } from '../features/monitor/useMonitorTarget';
import { Button } from '../components/Button';
import { WindowVirtualGrid } from '../components/WindowVirtualGrid';
import { staggerBannerShown, useStaggerState } from '../components/Queue/staggerState';
import { QueueStatsBar } from '../components/Queue/QueueStatsBar';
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
import { useQueueActions } from '../components/QueueNew/useQueueActions';
import { useDemoQueue } from '../components/QueueNew/useDemoQueue';
import { rowName } from '../components/QueueNew/format';
import { demoStagger, demoTimeline } from '../components/QueueNew/demoData';
import { DemoModeContext, DemoQueueControlContext } from '../components/QueueNew/demoMode';

type View = 'list' | 'printer' | 'timeline';
const VIEWS: { id: View; icon: typeof List; label: string }[] = [
  { id: 'list', icon: List, label: 'queueNew.view.list' },
  { id: 'printer', icon: Printer, label: 'queueNew.view.byPrinter' },
  { id: 'timeline', icon: Activity, label: 'queueNew.view.timeline' },
];
const parseView = oneOf<View>(['list', 'printer', 'timeline']);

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
  view: View;
  /** The made-up jobs over the real printers. */
  demo: boolean;
  /** The sections «By printer» shows folded to their header: a printer queue's id, or `auto`. */
  collapsed: string[];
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
  view: 'list', demo: true, collapsed: [], timelineAuto: true,
  search: '', searchMode: 'printers', statusFilter: 'all', locationFilter: 'all', hideOffline: false,
  listSort: 'start', listSortAsc: true, printerSort: 'name', printerSortAsc: true,
};
const PREFS_SCHEMA: PrefsSchema<QueuePagePrefs> = {
  view: parseView, demo: aBoolean, collapsed: aStringList, timelineAuto: aBoolean,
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
  const realActions = useQueueActions();
  // The monitor's «Open queue» names one printer (`?monitorPrinter=`): only its queue is shown until cleared.
  const [monitorTarget, clearMonitorTarget] = useMonitorTarget();

  const [prefs, updatePrefs] = usePersistedPrefs(QUEUE_PREFS_KEY, PREFS_DEFAULTS, PREFS_SCHEMA);
  // The demo: made-up jobs over the real printers, so the page can be judged with a full farm's load.
  const demo = prefs.demo;
  const toggleDemo = () => updatePrefs({ demo: !demo });

  // A link may name the view (?view=); otherwise the one this viewer last chose — but a link to an AutoQueue
  // job (`#auto-job-N`, a returned job's «see it in the AutoQueue») never lands on the timeline, which has no rows.
  const [view, setView] = useState<View>(() => parseView(searchParams.get('view'))
    ?? (isAutoAnchor(hash) && prefs.view === 'timeline' ? 'printer' : prefs.view));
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
  const { data: realFailed } = useIssueQueueItems(!demo);
  const { data: realAutoItems, isError: autoListFailed } = useQuery({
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
  // Shortest job first is a farm setting; the demo flips its own copy and writes nothing.
  const [demoShortestFirst, setDemoShortestFirst] = useState<boolean | null>(null);
  const farmShortestFirst = settings?.queue_shortest_first === true;
  const shortestFirst = demo && demoShortestFirst !== null ? demoShortestFirst : farmShortestFirst;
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
  const canChangeShortestFirst = demo || hasPermission('settings:update');
  const toggleShortestFirst = () => {
    if (demo) setDemoShortestFirst(!shortestFirst);
    else shortestFirstMutation.mutate(!shortestFirst);
  };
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
  // Not read yet, or not readable: never drawn as an empty AutoQueue.
  const autoListState = demo || realAutoItems ? 'ready' : autoListFailed ? 'unavailable' : 'loading';
  const actions = demo ? demoQueue.actions : realActions;
  const demoRefused = () => showToast(t('queueNew.demo.blocked'), 'info');

  // A queue's badge, its pause and its counters are the farm's own record; in the demo they follow the made-up
  // state instead: a running print (a paused one too — the pause is the printer's, the queue still prints), a halt
  // held until Resume, the jobs waiting and the ones below the queue.
  const shownQueues = useMemo(() => (!demo || !queues || !demoState ? queues : queues.map((queue): PrinterQueue => {
    const run = demoState.printing.some((row) => row.printer_id === queue.printer_id);
    const halt = demoState.halts[queue.id] ?? {};
    const below = (status: string) => demoState.failed.filter((item) => item.queue_id === queue.id && item.status === status).length;
    return {
      ...queue,
      status: run ? 'printing' : halt.status ?? 'idle',
      is_paused: halt.is_paused ?? false,
      pending_count: demoState.pending.filter((item) => item.queue_id === queue.id).length,
      failed_count: below('failed'),
      cancelled_count: below('cancelled'),
      skipped_count: below('skipped'),
    };
  })), [demo, queues, demoState]);

  // The server's «free at», refreshed here; the stats bar observes the same query.
  const { data: farmForecast } = useQuery({
    ...farmQueryResumeOptions,
    enabled: !demo,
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
  const filtering = view !== 'timeline';
  const filteredQueues = useMemo(() => {
    const all = shownQueues ?? [];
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
  }, [shownQueues, monitorTarget, filtering, prefs.search, prefs.searchMode, prefs.statusFilter, prefs.locationFilter, prefs.hideOffline, locationRows, locationIndex, statuses]);
  const filtersActive = monitorTarget !== null || (filtering && (prefs.search.trim() !== '' || prefs.statusFilter !== 'all'
    || prefs.locationFilter !== 'all' || prefs.hideOffline));
  const sortKey: ListSort = view === 'list' ? prefs.listSort : prefs.printerSort;
  const sortAsc = view === 'list' ? prefs.listSortAsc : prefs.printerSortAsc;
  // «Expected start» is the list's own order; every other is an order of the printers.
  const printerSort = view === 'timeline' || sortKey === 'start' ? null : sortKey;
  const forecastRows = useMemo(() => forecastById(demo ? undefined : farmForecast), [demo, farmForecast]);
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
    failed: demo ? demoState?.failed ?? [] : realFailed ?? [],
    autoItems: autoItems ?? [],
    statuses,
    shortestFirst,
    groupBatches,
    ordered: printerSort !== null,
    now,
  }), [orderedQueues, pending, printing, demo, demoState?.failed, realFailed, autoItems, statuses, shortestFirst, groupBatches, printerSort, now]);

  // ---- the job search: the rows whose job is named so, the AutoQueue's too ----
  const jobTerm = filtering && prefs.searchMode === 'jobs' ? prefs.search.trim().toLowerCase() : '';
  const jobMatch = useMemo(() => {
    if (!jobTerm) return null;
    const named = (...names: (string | null | undefined)[]) => names.some((name) => (name ?? '').toLowerCase().includes(jobTerm));
    return {
      // A batch is found whole when any of its copies is.
      entry: (entry: Entry) => entryRows(entry).some((row) => named(rowName(row.item))),
      active: (row: ActiveRow) => named(row.status?.subtask_name, row.status?.current_print, rowName(row.item)),
      finished: (row: FinishedRow) => named(row.status.subtask_name, row.status.current_print),
      failed: (entry: FailedEntry) => (entry.kind === 'failedGroup' ? entry.rows : [entry]).some((row) => named(rowName(row.item))),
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

  // One printer's card, or the AutoQueue's — always the last.
  const renderSection = (section: Section) => {
    const body = (
      <>
        {renderFinished(section.finished, false)}
        {renderActive(section.active, false)}
        <SortableContext items={section.entries.map((entry) => entry.key)} strategy={verticalListSortingStrategy}>
          {section.entries.map((entry) => renderEntry(entry, false))}
        </SortableContext>
        {section.queue && <QueueIssueActions queue={section.queue} entries={section.failed} actions={actions} />}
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
              title={printerSort === 'tag' ? t('printers.tagGroupHint') : undefined}>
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

  // ---- a link into the AutoQueue (`#auto-job-N`): once its rows are read, unfold it and bring the job into view ----
  const followedAnchor = useRef<string | null>(null);
  const [anchorTarget, setAnchorTarget] = useState<{ hash: string; block: string | null } | null>(null);
  useEffect(() => {
    if (!isAutoAnchor(hash)) {
      followedAnchor.current = null;
      return;
    }
    if (followedAnchor.current === hash || !autoItems || view === 'timeline') return;
    followedAnchor.current = hash;
    if (view === 'printer' && isCollapsed('auto')) toggleCollapsed('auto');
    const job = anchoredAutoJob(hash);
    const blocks = view === 'list' ? listBlocks : printerBlocks;
    const block = blocks.find((candidate) => (job != null && candidate.autoJobs?.includes(job)))
      ?? blocks.find((candidate) => candidate.autoJobs !== undefined);
    setAnchorTarget({ hash, block: block?.key ?? null });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per link, when the AutoQueue's rows are there
  }, [hash, autoItems, view]);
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
    .sort((a, b) => (a.printer_name ?? '').localeCompare(b.printer_name ?? '', undefined, { numeric: true })), [queues, monitorTarget]);
  // The demo's «time left»: when its made-up timeline's last print ends.
  const demoForecast = useMemo(() => {
    if (!demo || !demoState) return null;
    const timeline = demoTimeline(sortedQueues, demoState, now, 72);
    const end = Math.max(now, ...timeline.bars.map((bar) => (bar.finish ? Date.parse(bar.finish) : now)));
    const freeSeconds = Math.round((end - now) / 1000);
    return { free_at: new Date(end).toISOString(), free_seconds: freeSeconds, unknown_prints: 0, printers: [] };
  }, [demo, demoState, sortedQueues, now]);
  // The demo shows the strip with made-up phases, so it can be judged without switching the stagger on.
  const demoStaggerState = useMemo(
    () => (demo && demoState ? demoStagger(sortedQueues, demoState, (n) => t('queueNew.demo.phase', { n })) : null),
    [demo, demoState, sortedQueues, t],
  );
  // The stats tiles sit closer to the stagger strip when it is drawn below them.
  const staggerShown = staggerBannerShown(useStaggerState(demo ? demoStaggerState : undefined));
  const timelineItems = useMemo(() => [...(printing ?? []), ...(pending ?? [])], [printing, pending]);

  return (
    <DemoModeContext.Provider value={demo}>
    <DemoQueueControlContext.Provider value={demo ? demoQueue.toggleQueue : null}>
    <FarmQueueScope rows={{ pending, printing }}>
      <div className="space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="flex items-center gap-3 text-2xl font-bold text-white">
            <Calendar className="h-6 w-6 text-bambu-green" />
            {t('queueNew.title')}
          </h1>
          {monitorTarget && (
            <Button size="sm" variant="outline" onClick={clearMonitorTarget}>{t('monitor.clearTarget', { id: monitorTarget })}</Button>
          )}
          <div className="ml-auto flex items-center gap-2">
          <button type="button" onClick={toggleDemo} aria-pressed={demo} title={t('queueNew.demo.toggleHint')}
            className={`flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-xs font-medium ${demo
              ? 'border-purple-400/50 bg-purple-400/15 text-purple-700 dark:text-purple-300'
              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-gray hover:text-white'}`}>
            <FlaskConical className="h-3.5 w-3.5" />
            {t('queueNew.demo.toggle')}
          </button>
          {/* Shortest job first, as upstream's queue page had it: a snail, the term, and the full name on hover. */}
          <button type="button" onClick={toggleShortestFirst} aria-pressed={shortestFirst}
            disabled={!canChangeShortestFirst || shortestFirstMutation.isPending}
            title={t('queueNew.sjf.tooltip')} aria-label={t('queueNew.sjf.tooltip')} data-testid="queue-sjf"
            className={`flex items-center gap-1 rounded-lg border px-2 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${shortestFirst
              ? 'border-bambu-green bg-bambu-green/20 text-bambu-green'
              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-gray hover:border-bambu-gray hover:text-white'}`}>
            <Snail className="h-4 w-4" />
            <span className="hidden sm:inline">{t('queueNew.sjf.label')}</span>
            <span className={`h-1.5 w-1.5 rounded-full ${shortestFirst ? 'bg-bambu-green' : 'bg-bambu-gray'}`} />
          </button>
          {/* The app's one view switch, as on the Printers page. */}
          <ListViewToggle value={view} onChange={changeView}
            options={VIEWS.map(({ id, icon, label }) => ({ value: id, icon, label: t(label) }))} />
          <OpenMonitorButton view="queues" sort={view === 'printer' ? prefs.printerSort : undefined} />
          </div>
        </div>

        {view !== 'timeline' && shownQueues && shownQueues.length > 0 && (
          <QueueToolbar<ListSort>
            search={prefs.search}
            onSearchChange={(search) => updatePrefs({ search })}
            searchPlaceholder={prefs.searchMode === 'jobs' ? t('queueNew.search.jobs') : undefined}
            searchMode={(
              <div role="group" aria-label={t('queueNew.search.mode')} className="flex items-center gap-0.5 rounded-md bg-bambu-dark-secondary p-0.5 text-xs">
                {([['printers', Printer, 'queueNew.search.printers'], ['jobs', FileText, 'queueNew.search.jobsMode']] as const).map(([mode, Icon, label]) => (
                  <button key={mode} type="button" aria-pressed={prefs.searchMode === mode} title={t(label)} aria-label={t(label)}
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

        {/* The farm at a glance: printing, waiting, awaiting routing, time left, the queues stopped and the jobs
            waiting for a person. */}
        {!isLoading && shownQueues && shownQueues.length > 0 && !(demo && !demoState) && (
          <QueueStatsBar
            className={staggerShown ? 'mb-2' : ''}
            queues={shownQueues}
            unassignedCount={(autoItems ?? []).filter((item) => item.status === 'pending').length}
            autoFailedCount={(autoItems ?? []).filter((item) => item.status === 'failed').length}
            pendingCount={demo ? pending?.length ?? 0 : undefined}
            forecast={demo ? demoForecast : undefined}
          />
        )}

        {/* The staggered start's slots — per phase or room when the farm is split; hidden while it is off. */}
        <StaggerBanner className="" demoState={demo ? demoStaggerState : undefined} />

        {(isLoading || (demo && !demoState)) && <LoadingBlock label={t('common.loading')} />}

        {!isLoading && !(demo && !demoState) && view === 'timeline' && (
          sortedQueues.length > 0
            ? (
              <QueueTimeline
                queues={sortedQueues}
                items={timelineItems}
                autoItems={autoItems ?? []}
                autoForecast={prefs.timelineAuto}
                onToggleAutoForecast={() => updatePrefs({ timelineAuto: !prefs.timelineAuto })}
                timeFormat={timeFormat}
                onEditItem={demo ? demoRefused : setEditing}
                onCancelItem={(item) => actions.cancel.mutate(item.id)}
                onCancelBatch={(batchId, queueId) => actions.cancelBatch.mutate({ batchId, queueId })}
                demoState={demo ? demoState : null}
              />
            )
            : <p className="py-12 text-center text-bambu-gray">{t('queueNew.empty')}</p>
        )}

        {!isLoading && !(demo && !demoState) && view !== 'timeline' && (
          <>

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

            {filtersActive && filteredQueues.length === 0 && (
              <p className="py-4 text-center text-sm text-bambu-gray" data-testid="queue-no-printers-match">{t('printers.noSearchResults')}</p>
            )}
            {nothingFound && filteredQueues.length > 0 && (
              <p className="py-4 text-center text-sm text-bambu-gray" data-testid="queue-no-jobs-match">{t('queueNew.search.noJobs')}</p>
            )}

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
                  <WindowVirtualGrid
                    items={printerBlocks}
                    columns={1}
                    estimateRowHeight={SECTION_ESTIMATE}
                    rowGap={16}
                    virtualizeAfter={SECTIONS_VIRTUALIZE_AFTER}
                    className="space-y-4"
                    rowClassName=""
                    getItemKey={(block) => block.key}
                    renderItem={(block) => <Fragment key={block.key}>{block.render()}</Fragment>}
                    scrollToKey={anchorTarget?.block}
                    testId="queue-sections"
                    debugId="queue-sections"
                  />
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
    </DemoQueueControlContext.Provider>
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
