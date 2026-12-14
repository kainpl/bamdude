/**
 * The downtime waits («Extended maintenance», spec downtime-waits): the pauses that were no
 * incident — the printer stood for a person (the filament ran out, the door, a pause in the file,
 * the plate not cleared). The server filters, counts and pages; this list sends the filters and
 * shows the page it gets. An open wait's duration runs; a bound BamDude did not see (a restart, a
 * reconnect) is marked «~». A person with the update right marks a wait «not counted» and writes
 * its note.
 */
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Pencil, Timer } from 'lucide-react';
import { api, type DowntimeWait, type DowntimeWaitQuery, type DowntimeWaitReason } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { comparePrinterNames } from '../../utils/printerLabel';
import { formatDateTime, formatDuration, parseUTCDate } from '../../utils/date';
import { Card, CardContent } from '../Card';
import { Select } from '../Select';
import { Pager } from './Pager';
import { DATE_FIELD, dayAfter, dayStart } from './period';
import { WaitEditModal } from './WaitEditModal';

const PAGE_SIZE = 50;
const TICK_MS = 30_000;

/** The reasons in the order the filter offers them. */
const WAIT_REASONS: DowntimeWaitReason[] = [
  'filament_runout',
  'door_open',
  'slicer_pause',
  'person_pause',
  'plate_check',
  'printer_message',
  'plate_not_cleared',
  'farm_startup_hold',
  'plate_changer_empty',
  'unknown',
];

function Approximate() {
  const { t } = useTranslation();
  return (
    <span data-hint={t('downtime.waits.approximate')} className="mr-0.5 cursor-help text-amber-700 dark:text-amber-400">
      ~
    </span>
  );
}

export function WaitsJournal() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('maintenance:update');

  const [printerId, setPrinterId] = useState('');
  const [reason, setReason] = useState<DowntimeWaitReason | ''>('');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');
  const [includeNotCounted, setIncludeNotCounted] = useState(false);
  const [page, setPage] = useState(0);
  const [editing, setEditing] = useState<DowntimeWait | null>(null);
  const [now, setNow] = useState(() => Date.now());

  // An open wait's duration runs on a tick of its own.
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), TICK_MS);
    return () => window.clearInterval(id);
  }, []);

  const query: DowntimeWaitQuery = useMemo(
    () => ({
      printer_id: printerId ? Number(printerId) : undefined,
      reason: reason || undefined,
      since: since ? dayStart(since) : undefined,
      until: until ? dayAfter(until) : undefined,
      include_not_counted: includeNotCounted || undefined,
      limit: PAGE_SIZE,
      offset: page * PAGE_SIZE,
    }),
    [printerId, reason, since, until, includeNotCounted, page],
  );

  // A changed filter is a new list: back to its first page.
  useEffect(() => {
    setPage(0);
  }, [printerId, reason, since, until, includeNotCounted]);

  const { data, isLoading, isError } = useQuery({
    queryKey: ['downtime', 'waits', query],
    queryFn: () => api.getDowntimeWaits(query),
    placeholderData: (previous) => previous,
  });
  const { data: printers } = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters });
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const timeFormat = settings?.time_format || 'system';
  const dateFormat = settings?.date_format || 'system';

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const lastPage = Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
  const sortedPrinters = [...(printers ?? [])].sort((a, b) => comparePrinterNames(a.name, b.name));

  const duration = (wait: DowntimeWait) => {
    if (wait.duration_seconds != null) return formatDuration(wait.duration_seconds, t);
    const start = parseUTCDate(wait.started_at);
    return start ? formatDuration(Math.max(0, (now - start.getTime()) / 1000), t) : '–';
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <label htmlFor="downtime-wait-filter-printer" className="block text-xs text-bambu-gray">{t('downtime.waits.filters.printer')}</label>
          <Select id="downtime-wait-filter-printer" size="sm" className="min-w-0" value={printerId} onChange={(e) => setPrinterId(e.target.value)}>
            <option value="">{t('downtime.waits.filters.allPrinters')}</option>
            {sortedPrinters.map((printer) => (
              <option key={printer.id} value={printer.id}>{printer.name}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-wait-filter-reason" className="block text-xs text-bambu-gray">{t('downtime.waits.filters.reason')}</label>
          <Select
            id="downtime-wait-filter-reason"
            size="sm"
            className="min-w-0"
            value={reason}
            onChange={(e) => setReason(e.target.value as DowntimeWaitReason | '')}
          >
            <option value="">{t('downtime.waits.filters.allReasons')}</option>
            {WAIT_REASONS.map((code) => (
              <option key={code} value={code}>{t(`downtime.waits.reasons.${code}`)}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-wait-filter-since" className="block text-xs text-bambu-gray">{t('downtime.waits.filters.since')}</label>
          <input id="downtime-wait-filter-since" type="date" value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} className={DATE_FIELD} />
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-wait-filter-until" className="block text-xs text-bambu-gray">{t('downtime.waits.filters.until')}</label>
          <input id="downtime-wait-filter-until" type="date" value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} className={DATE_FIELD} />
        </div>
        <label className="flex h-8 items-center gap-2 text-sm text-bambu-gray">
          <input type="checkbox" checked={includeNotCounted} onChange={(e) => setIncludeNotCounted(e.target.checked)} className="accent-bambu-green" />
          {t('downtime.waits.filters.includeNotCounted')}
        </label>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.printer')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.reason')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.start')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.duration')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.print')}</th>
                  <th className="px-4 py-3 font-medium">{t('downtime.waits.columns.note')}</th>
                  {canEdit && <th className="w-10 px-4 py-3" />}
                </tr>
              </thead>
              <tbody>
                {items.map((wait) => (
                  <tr
                    key={wait.id}
                    data-testid={`downtime-wait-row-${wait.id}`}
                    className={`border-b border-bambu-dark-tertiary/50 ${wait.not_counted ? 'opacity-60' : ''}`}
                  >
                    <td className="px-4 py-3 text-white">
                      {wait.printer_name}
                      {wait.not_counted && (
                        <span className="ml-2 rounded bg-bambu-dark-tertiary px-1.5 py-0.5 text-xs text-bambu-gray">
                          {t('downtime.waits.notCounted')}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <span className="text-white">{t(`downtime.waits.reasons.${wait.reason}`)}</span>
                      {(wait.hms_code || wait.hms_text) && (
                        <p className="text-xs text-bambu-gray">
                          {wait.hms_code && <span className="font-mono">{wait.hms_code}</span>}
                          {wait.hms_code && wait.hms_text && ' · '}
                          {wait.hms_text}
                        </p>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-white">
                      {wait.start_approximate && <Approximate />}
                      {formatDateTime(wait.started_at, timeFormat, dateFormat)}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-bambu-gray">
                      {wait.ended_at === null ? (
                        <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-400">
                          <Timer className="w-3.5 h-3.5" />
                          {duration(wait)}
                        </span>
                      ) : (
                        <>
                          {wait.end_approximate && <Approximate />}
                          {duration(wait)}
                        </>
                      )}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray">
                      {wait.archive_id != null ? (
                        <Link to={`/archives?highlight=${wait.archive_id}`} className="text-bambu-green hover:underline">
                          {wait.print_name || t('downtime.events.openPrint')}
                        </Link>
                      ) : (
                        wait.print_name || '–'
                      )}
                    </td>
                    <td className="max-w-xs break-words px-4 py-3 text-bambu-gray">{wait.note || ''}</td>
                    {canEdit && (
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          onClick={() => setEditing(wait)}
                          aria-label={t('downtime.waits.edit', { printer: wait.printer_name })}
                          data-hint={t('downtime.waits.editHint')}
                          className="p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary"
                        >
                          <Pencil className="w-4 h-4" />
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
            {!isLoading && items.length === 0 && (
              <p className="py-12 text-center text-bambu-gray">
                {isError ? t('downtime.waits.loadFailed') : t('downtime.waits.empty')}
              </p>
            )}
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
          </div>
        </CardContent>
      </Card>

      <Pager totalLabel={t('downtime.waits.total', { count: total })} page={page} lastPage={lastPage} onPage={setPage} />

      {editing && <WaitEditModal wait={editing} onClose={() => setEditing(null)} />}
    </div>
  );
}
