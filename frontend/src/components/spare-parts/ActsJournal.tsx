/**
 * The act journal, newest first, filtered, counted and paged by the server: the code (with the
 * items it moved), the kind, when, who, the printer, the downtime record and the note. The search
 * finds an act by its code (`SA-0042`, `42`). Given an item, it is that item's own journal. A row's
 * code opens the act.
 */
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Search } from 'lucide-react';
import { api, type SparePartActKind, type SparePartActQuery } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateTime } from '../../utils/date';
import { Card, CardContent } from '../Card';
import { PaginationBar } from '../PaginationBar';
import { Select } from '../Select';
import { ActModal } from './ActModal';
import { ACT_KINDS, dayAfter, dayStart } from './stockFormat';

const DEBOUNCE_MS = 250;
const PER_PAGE_OPTIONS = [25, 50, 100, 200];
const FIELD =
  'h-8 px-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

export function ActsJournal({ itemId }: { itemId?: number }) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const timeFormat = settings?.time_format || 'system';
  const dateFormat = settings?.date_format || 'system';
  const [kind, setKind] = useState<SparePartActKind | ''>('');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');
  const [search, setSearch] = useState('');
  const [term, setTerm] = useState('');
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(50);
  const [openAct, setOpenAct] = useState<number | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);
  // A changed filter is a new list: back to its first page.
  useEffect(() => {
    setPage(1);
  }, [kind, since, until, term, perPage]);

  const query: SparePartActQuery = {
    item_id: itemId,
    kind: kind || undefined,
    since: since ? dayStart(since) : undefined,
    until: until ? dayAfter(until) : undefined,
    q: term || undefined,
    limit: perPage,
    offset: (page - 1) * perPage,
  };
  const { data, isLoading } = useQuery({
    queryKey: ['spare-parts', 'acts', query],
    queryFn: () => api.getSparePartActs(query),
    placeholderData: (previous) => previous,
  });
  const acts = data?.items ?? [];
  const total = data?.total ?? 0;
  const idPrefix = itemId === undefined ? 'acts' : `item-${itemId}-acts`;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-kind`} className="block text-xs text-bambu-gray">{t('spareParts.acts.kind')}</label>
          <Select id={`${idPrefix}-kind`} size="sm" value={kind} onChange={(e) => setKind(e.target.value as SparePartActKind | '')}>
            <option value="">{t('spareParts.acts.allKinds')}</option>
            {ACT_KINDS.map((value) => (
              <option key={value} value={value}>{t(`spareParts.actKind.${value}`)}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-since`} className="block text-xs text-bambu-gray">{t('spareParts.acts.since')}</label>
          <input id={`${idPrefix}-since`} type="date" value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} className={FIELD} />
        </div>
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-until`} className="block text-xs text-bambu-gray">{t('spareParts.acts.until')}</label>
          <input id={`${idPrefix}-until`} type="date" value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} className={FIELD} />
        </div>
        <div className="relative w-48 max-w-full">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-bambu-gray" />
          <input
            type="search"
            value={search}
            aria-label={t('spareParts.acts.search')}
            placeholder={t('spareParts.acts.searchPlaceholder')}
            onChange={(e) => setSearch(e.target.value)}
            className={`${FIELD} w-full pl-8`}
          />
        </div>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.code')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.kind')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.date')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.who')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.printer')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.record')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.acts.note')}</th>
                </tr>
              </thead>
              <tbody>
                {acts.map((act) => (
                  <tr key={act.id} data-testid={`spare-part-act-${act.id}`} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30">
                    <td className="px-4 py-3">
                      <button type="button" onClick={() => setOpenAct(act.id)} className="font-medium text-white hover:text-bambu-green">
                        {act.code}
                      </button>
                      {act.item_names.length > 0 && <p className="text-xs text-bambu-gray">{act.item_names.join(', ')}</p>}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray">
                      {t(`spareParts.actKind.${act.kind}`)}
                      {act.reversed_by_code && (
                        <span className="ml-1 text-xs text-amber-400">{t('spareParts.acts.reversedBy', { code: act.reversed_by_code })}</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-white">{formatDateTime(act.occurred_at, timeFormat, dateFormat)}</td>
                    <td className="px-4 py-3 text-bambu-gray">{act.created_by_name ?? '–'}</td>
                    <td className="px-4 py-3 text-bambu-gray">{act.printer_name || '–'}</td>
                    <td className="px-4 py-3">
                      {act.downtime_record_id !== null ? (
                        <Link to={`/maintenance/downtime/${act.downtime_record_id}`} className="text-bambu-green hover:underline">
                          {t('spareParts.act.recordLink', { id: act.downtime_record_id })}
                        </Link>
                      ) : (
                        <span className="text-bambu-gray">–</span>
                      )}
                    </td>
                    <td className="max-w-xs truncate px-4 py-3 text-bambu-gray">{act.note ?? '–'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
            {!isLoading && acts.length === 0 && <p className="py-12 text-center text-bambu-gray">{t('spareParts.acts.empty')}</p>}
          </div>
          {total > 0 && (
            <PaginationBar
              page={page}
              totalPages={Math.max(1, Math.ceil(total / perPage))}
              perPage={perPage}
              total={total}
              onPageChange={setPage}
              onPerPageChange={setPerPage}
              items={t('spareParts.acts.actsNoun', { count: total })}
              perPageOptions={PER_PAGE_OPTIONS}
              allowAll={false}
            />
          )}
        </CardContent>
      </Card>

      {openAct !== null && <ActModal key={openAct} actId={openAct} onClose={() => setOpenAct(null)} />}
    </div>
  );
}
