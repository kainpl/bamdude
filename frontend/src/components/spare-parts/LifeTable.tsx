/**
 * The service-life tab: the installable items — the longest-lived first, as the server orders them
 * — with how many of their parts wore out on a printer, the mean hours those ran, and how many are
 * on printers now. Two manufacturers' nozzles side by side are the comparison this is for. The
 * server filters, pages and computes; a row opens the item.
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { Search } from 'lucide-react';
import { api, type SparePartGroup, type SparePartLifeQuery } from '../../api/client';
import { Card, CardContent } from '../Card';
import { PaginationBar } from '../PaginationBar';
import { Select } from '../Select';
import { formatQuantity } from './stockFormat';

const DEBOUNCE_MS = 250;
const PER_PAGE_OPTIONS = [25, 50, 100, 200];
const SEARCH_FIELD =
  'w-full h-8 pl-8 pr-3 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

export function LifeTable({ groups }: { groups: SparePartGroup[] }) {
  const { t } = useTranslation();
  const [groupId, setGroupId] = useState('');
  const [search, setSearch] = useState('');
  const [term, setTerm] = useState('');
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(50);

  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);
  // A changed filter is a new list: back to its first page.
  useEffect(() => {
    setPage(1);
  }, [groupId, term, perPage]);

  const query: SparePartLifeQuery = {
    group_id: groupId ? Number(groupId) : undefined,
    q: term || undefined,
    limit: perPage,
    offset: (page - 1) * perPage,
  };
  const { data, isLoading } = useQuery({
    queryKey: ['spare-parts', 'life', query],
    queryFn: () => api.getSparePartLife(query),
    placeholderData: (previous) => previous,
  });
  const rows = data?.items ?? [];
  const total = data?.total ?? 0;
  // Life is a fact of parts that go on a printer: only their groups.
  const lifeGroups = groups.filter((group) => group.installable && !group.is_archived);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-64 max-w-full">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-bambu-gray" />
          <input
            type="search"
            value={search}
            aria-label={t('spareParts.life.search')}
            placeholder={t('spareParts.searchPlaceholder')}
            onChange={(e) => setSearch(e.target.value)}
            className={SEARCH_FIELD}
          />
        </div>
        <Select
          size="sm"
          aria-label={t('spareParts.stock.group')}
          className="min-w-0"
          value={groupId}
          onChange={(e) => setGroupId(e.target.value)}
        >
          <option value="">{t('spareParts.allGroups')}</option>
          {lifeGroups.map((group) => (
            <option key={group.id} value={group.id}>
              {group.name}
            </option>
          ))}
        </Select>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className="px-4 py-3 font-medium">{t('spareParts.items.name')}</th>
                  <th className="px-4 py-3 font-medium text-right">{t('spareParts.life.retired')}</th>
                  <th className="px-4 py-3 font-medium text-right">{t('spareParts.life.meanHours')}</th>
                  <th className="px-4 py-3 font-medium text-right">{t('spareParts.life.onPrinters')}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id} data-testid={`spare-part-life-${row.id}`} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30">
                    <td className="px-4 py-3">
                      <Link to={`/maintenance/spare-parts/items/${row.id}`} className="text-white hover:text-bambu-green">
                        {row.name}
                      </Link>
                      {row.is_archived && <span className="ml-2 text-xs text-bambu-gray">{t('spareParts.archived')}</span>}
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums text-white">{row.retired}</td>
                    <td className="px-4 py-3 text-right tabular-nums text-white">
                      {row.mean_hours === null ? '–' : formatQuantity(row.mean_hours)}
                    </td>
                    <td className="px-4 py-3 text-right tabular-nums text-bambu-gray">{row.on_printers}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
            {!isLoading && rows.length === 0 && <p className="py-12 text-center text-bambu-gray">{t('spareParts.life.empty')}</p>}
          </div>
          {total > 0 && (
            <PaginationBar
              page={page}
              totalPages={Math.max(1, Math.ceil(total / perPage))}
              perPage={perPage}
              total={total}
              onPageChange={setPage}
              onPerPageChange={setPerPage}
              items={t('spareParts.stock.itemsNoun', { count: total })}
              perPageOptions={PER_PAGE_OPTIONS}
              allowAll={false}
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
