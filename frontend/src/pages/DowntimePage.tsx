/**
 * The downtime journal («Extended maintenance»); the route opens it only while
 * the farm keeps the journal.
 *
 * The server filters, counts and pages — this page sends the filters and shows
 * the page it gets. Selection is of rows on the current page; the bulk cause
 * goes to exactly those ids. «Statistics» is the server's figures for a period
 * and a grouping; the last tab holds the catalogue the journal names: the
 * causes and the HMS codes that open no record.
 */
import { useEffect, useMemo, useState, type MouseEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { BarChart3, ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, ClipboardList, FilePlus, ListTree, Tags, Timer } from 'lucide-react';
import { api, type DowntimeRecord, type DowntimeRecordQuery } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { formatDateTime, formatDuration, parseUTCDate } from '../utils/date';
import { Card, CardContent } from '../components/Card';
import { Button } from '../components/Button';
import { Select } from '../components/Select';
import { BulkCauseModal } from '../components/downtime/BulkCauseModal';
import { ManualRecordModal } from '../components/downtime/ManualRecordModal';
import { CausesEditor } from '../components/downtime/CausesEditor';
import { HmsExclusionsEditor } from '../components/downtime/HmsExclusionsEditor';
import { DowntimeStats } from '../components/downtime/DowntimeStats';

const PAGE_SIZE = 50;
const DATE_FIELD =
  'h-8 px-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';
type StateFilter = 'all' | 'open' | 'closed';
type Tab = 'journal' | 'stats' | 'catalog';

/** The start of a local day, and of the day after, as the server's UTC instants. */
function dayStart(day: string): string {
  return new Date(`${day}T00:00`).toISOString();
}
function dayAfter(day: string): string {
  const next = new Date(`${day}T00:00`);
  next.setDate(next.getDate() + 1);
  return next.toISOString();
}

function Journal() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('maintenance:update');

  const [state, setState] = useState<StateFilter>('all');
  const [withoutCause, setWithoutCause] = useState(false);
  const [printerId, setPrinterId] = useState('');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');
  const [includeDismissed, setIncludeDismissed] = useState(false);
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<number[]>([]);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);

  const query: DowntimeRecordQuery = useMemo(
    () => ({
      state,
      without_cause: withoutCause || undefined,
      printer_id: printerId ? Number(printerId) : undefined,
      since: since ? dayStart(since) : undefined,
      until: until ? dayAfter(until) : undefined,
      include_dismissed: includeDismissed || undefined,
      limit: PAGE_SIZE,
      offset: page * PAGE_SIZE,
    }),
    [state, withoutCause, printerId, since, until, includeDismissed, page],
  );

  // A changed filter is a new list: back to its first page, nothing selected.
  useEffect(() => {
    setPage(0);
  }, [state, withoutCause, printerId, since, until, includeDismissed]);
  useEffect(() => {
    setSelected([]);
  }, [query]);

  const { data, isLoading, isError } = useQuery({
    queryKey: ['downtime', 'records', query],
    queryFn: () => api.getDowntimeRecords(query),
    placeholderData: (previous) => previous,
  });
  const { data: printers } = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters });
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const timeFormat = settings?.time_format || 'system';
  const dateFormat = settings?.date_format || 'system';

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const lastPage = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
  const pageIds = items.map((record) => record.id);
  const allSelected = pageIds.length > 0 && pageIds.every((id) => selected.includes(id));
  const someSelected = selected.length > 0 && !allSelected;

  const toggle = (id: number) => setSelected((list) => (list.includes(id) ? list.filter((x) => x !== id) : [...list, id]));
  const toggleAll = () => setSelected(allSelected ? [] : pageIds);

  const sortedPrinters = [...(printers ?? [])].sort((a, b) => a.name.localeCompare(b.name));

  const duration = (record: DowntimeRecord) => {
    if (record.duration_seconds != null) return formatDuration(record.duration_seconds, t);
    const start = parseUTCDate(record.started_at);
    return start ? formatDuration(Math.max(0, (Date.now() - start.getTime()) / 1000), t) : '–';
  };
  const who = (record: DowntimeRecord) =>
    record.handled_by_name ?? (record.opened_by === 'system' ? t('downtime.journal.system') : '–');

  const openRow = (e: MouseEvent<HTMLTableRowElement>, id: number) => {
    // A click on the checkbox or a link does its own thing.
    if ((e.target as HTMLElement).closest('input, a, button, label')) return;
    navigate(`/maintenance/downtime/${id}`);
  };

  const pagerButton = 'p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary disabled:opacity-30';

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <label htmlFor="downtime-filter-state" className="block text-xs text-bambu-gray">{t('downtime.journal.filters.state')}</label>
          <Select id="downtime-filter-state" size="sm" value={state} onChange={(e) => setState(e.target.value as StateFilter)}>
            <option value="all">{t('downtime.journal.filters.all')}</option>
            <option value="open">{t('downtime.journal.filters.open')}</option>
            <option value="closed">{t('downtime.journal.filters.closed')}</option>
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-filter-printer" className="block text-xs text-bambu-gray">{t('downtime.journal.filters.printer')}</label>
          <Select id="downtime-filter-printer" size="sm" className="min-w-0" value={printerId} onChange={(e) => setPrinterId(e.target.value)}>
            <option value="">{t('downtime.journal.filters.allPrinters')}</option>
            {sortedPrinters.map((printer) => (
              <option key={printer.id} value={printer.id}>{printer.name}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-filter-since" className="block text-xs text-bambu-gray">{t('downtime.journal.filters.since')}</label>
          <input id="downtime-filter-since" type="date" value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} className={DATE_FIELD} />
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-filter-until" className="block text-xs text-bambu-gray">{t('downtime.journal.filters.until')}</label>
          <input id="downtime-filter-until" type="date" value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} className={DATE_FIELD} />
        </div>
        <label className="flex h-8 items-center gap-2 text-sm text-bambu-gray">
          <input type="checkbox" checked={withoutCause} onChange={(e) => setWithoutCause(e.target.checked)} className="accent-bambu-green" />
          {t('downtime.journal.filters.withoutCause')}
        </label>
        <label className="flex h-8 items-center gap-2 text-sm text-bambu-gray">
          <input type="checkbox" checked={includeDismissed} onChange={(e) => setIncludeDismissed(e.target.checked)} className="accent-bambu-green" />
          {t('downtime.journal.filters.includeDismissed')}
        </label>
        <div className="ml-auto flex items-center gap-2">
          {canEdit && selected.length > 0 && (
            <>
              <span className="text-sm text-bambu-gray">{t('downtime.journal.selected', { count: selected.length })}</span>
              <Button variant="secondary" size="sm" onClick={() => setBulkOpen(true)}>
                <Tags className="w-4 h-4" />
                {t('downtime.journal.assignCause')}
              </Button>
            </>
          )}
          {canEdit && (
            <Button size="sm" onClick={() => setManualOpen(true)}>
              <FilePlus className="w-4 h-4" />
              {t('downtime.journal.newRecord')}
            </Button>
          )}
        </div>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  {canEdit && (
                    <th className="w-10 px-4 py-3">
                      <input
                        type="checkbox"
                        checked={allSelected}
                        ref={(el) => {
                          if (el) el.indeterminate = someSelected;
                        }}
                        onChange={toggleAll}
                        disabled={pageIds.length === 0}
                        aria-label={t('downtime.journal.selectAll')}
                        className="accent-bambu-green cursor-pointer"
                      />
                    </th>
                  )}
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.printer')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.start')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.end')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.duration')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.cause')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.journal.columns.who')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((record) => (
                  <tr
                    key={record.id}
                    data-testid={`downtime-row-${record.id}`}
                    onClick={(e) => openRow(e, record.id)}
                    className="cursor-pointer border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30"
                  >
                    {canEdit && (
                      <td className="px-4 py-3">
                        <input
                          type="checkbox"
                          checked={selected.includes(record.id)}
                          onChange={() => toggle(record.id)}
                          aria-label={t('downtime.journal.selectRow', { printer: record.printer_name })}
                          className="accent-bambu-green cursor-pointer"
                        />
                      </td>
                    )}
                    <td className="px-4 py-3 text-white">
                      <Link
                        to={`/maintenance/downtime/${record.id}`}
                        className="hover:text-bambu-green"
                        aria-label={t('downtime.journal.openRecord', { printer: record.printer_name })}
                      >
                        {record.printer_name}
                      </Link>
                      {record.not_downtime && (
                        <span className="ml-2 rounded bg-bambu-dark-tertiary px-1.5 py-0.5 text-xs text-bambu-gray">
                          {t('downtime.journal.notDowntime')}
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-white">{formatDateTime(record.started_at, timeFormat, dateFormat)}</td>
                    <td className="whitespace-nowrap px-4 py-3">
                      {record.ended_at ? (
                        <span className="text-white">{formatDateTime(record.ended_at, timeFormat, dateFormat)}</span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-400">
                          <Timer className="w-3.5 h-3.5" />
                          {t('downtime.journal.ongoing')}
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-bambu-gray">{duration(record)}</td>
                    <td className="px-4 py-3">
                      {record.cause_name ? (
                        <span className="text-white">{record.cause_name}</span>
                      ) : (
                        <span className="text-amber-700 dark:text-amber-400">{t('downtime.journal.withoutCause')}</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray">{who(record)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!isLoading && items.length === 0 && (
              <p className="py-12 text-center text-bambu-gray">
                {isError ? t('downtime.journal.loadFailed') : t('downtime.journal.empty')}
              </p>
            )}
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
          </div>
        </CardContent>
      </Card>

      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-bambu-gray">
        <span>{t('downtime.journal.total', { count: total })}</span>
        {lastPage > 0 && (
          <div className="flex items-center gap-1">
            <button type="button" onClick={() => setPage(0)} disabled={page <= 0} className={pagerButton} aria-label={t('downtime.journal.pages.first')} data-hint={t('downtime.journal.pages.first')}>
              <ChevronsLeft className="w-4 h-4" />
            </button>
            <button type="button" onClick={() => setPage((p) => Math.max(0, p - 1))} disabled={page <= 0} className={pagerButton} aria-label={t('downtime.journal.pages.previous')} data-hint={t('downtime.journal.pages.previous')}>
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span className="px-2">{page + 1} / {lastPage + 1}</span>
            <button type="button" onClick={() => setPage((p) => Math.min(lastPage, p + 1))} disabled={page >= lastPage} className={pagerButton} aria-label={t('downtime.journal.pages.next')} data-hint={t('downtime.journal.pages.next')}>
              <ChevronRight className="w-4 h-4" />
            </button>
            <button type="button" onClick={() => setPage(lastPage)} disabled={page >= lastPage} className={pagerButton} aria-label={t('downtime.journal.pages.last')} data-hint={t('downtime.journal.pages.last')}>
              <ChevronsRight className="w-4 h-4" />
            </button>
          </div>
        )}
      </div>

      {bulkOpen && (
        <BulkCauseModal
          recordIds={selected}
          onClose={() => setBulkOpen(false)}
          onDone={(updated) => {
            setBulkOpen(false);
            setSelected([]);
            void queryClient.invalidateQueries({ queryKey: ['downtime'] });
            showToast(t('downtime.bulk.done', { count: updated }), 'success');
          }}
        />
      )}
      {manualOpen && (
        <ManualRecordModal
          printers={printers ?? []}
          onClose={() => setManualOpen(false)}
          onCreated={(record) => {
            setManualOpen(false);
            void queryClient.invalidateQueries({ queryKey: ['downtime'] });
            showToast(t('downtime.manual.created'), 'success');
            navigate(`/maintenance/downtime/${record.id}`);
          }}
          onAlreadyOpen={(recordId) => {
            setManualOpen(false);
            showToast(t('downtime.manual.alreadyOpen'), 'info');
            navigate(`/maintenance/downtime/${recordId}`);
          }}
        />
      )}
    </div>
  );
}

export function DowntimePage() {
  const { t } = useTranslation();
  const [tab, setTab] = useState<Tab>('journal');
  const tabs: { id: Tab; label: string; icon: typeof ClipboardList }[] = [
    { id: 'journal', label: t('downtime.tabs.journal'), icon: ClipboardList },
    { id: 'stats', label: t('downtime.tabs.stats'), icon: BarChart3 },
    { id: 'catalog', label: t('downtime.tabs.catalog'), icon: ListTree },
  ];

  return (
    <div className="p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="flex items-center gap-3 text-2xl font-bold text-white">
          <Timer className="w-6 h-6 text-bambu-green" />
          {t('downtime.title')}
        </h1>
        <div role="tablist" className="flex h-8 items-center rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
          {tabs.map(({ id, label, icon: Icon }, index) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              onClick={() => setTab(id)}
              className={`flex h-full items-center gap-1.5 px-3 text-xs font-medium transition-colors ${
                index === 0 ? 'rounded-l-lg' : ''
              } ${index === tabs.length - 1 ? 'rounded-r-lg' : ''} ${
                tab === id ? 'bg-bambu-green text-white' : 'text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'journal' ? (
        <Journal />
      ) : tab === 'stats' ? (
        <DowntimeStats />
      ) : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2 items-start">
          <CausesEditor />
          <HmsExclusionsEditor />
        </div>
      )}
    </div>
  );
}
