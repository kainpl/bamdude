/**
 * The stock tab: the catalog's items with what is in stock, paged by the server — what is left
 * (new and used parts for an installable item, else the quantity with its unit), the minimum and
 * the value. The stock's value and its used parts above the table are the server's summary; the
 * page never sums its rows. «Receipt» brings parts in, «Inventory» counts the items listed.
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { ClipboardCheck, PackagePlus, Search } from 'lucide-react';
import { api, type SparePartGroup, type SparePartStockQuery, type SparePartStockRow } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useSparePartsSummary } from '../../hooks/useSparePartsSummary';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { Button } from '../Button';
import { Card, CardContent } from '../Card';
import { PaginationBar } from '../PaginationBar';
import { Select } from '../Select';
import { InventoryModal } from './InventoryModal';
import { ReceiptModal } from './ReceiptModal';
import { formatQuantity, remainingText } from './stockFormat';

const DEBOUNCE_MS = 250;
const PER_PAGE_OPTIONS = [25, 50, 100, 200];
const SEARCH_FIELD =
  'w-full h-8 pl-8 pr-3 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

export function StockTable({ groups }: { groups: SparePartGroup[] }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canWrite = hasPermission('spare_parts:update');
  const { data: settings } = useUiPreferences();
  const currency = settings?.currency;
  const [groupId, setGroupId] = useState('');
  const [search, setSearch] = useState('');
  const [term, setTerm] = useState('');
  const [belowMin, setBelowMin] = useState(false);
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(50);
  const [receiptOpen, setReceiptOpen] = useState(false);
  const [counting, setCounting] = useState<SparePartStockRow[] | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setTerm(search.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);
  // A changed filter is a new list: back to its first page.
  useEffect(() => {
    setPage(1);
  }, [groupId, term, belowMin, perPage]);

  const query: SparePartStockQuery = {
    group_id: groupId ? Number(groupId) : undefined,
    q: term || undefined,
    below_min: belowMin || undefined,
    limit: perPage,
    offset: (page - 1) * perPage,
  };
  const { data, isLoading } = useQuery({
    queryKey: ['spare-parts', 'stock', query],
    queryFn: () => api.getSparePartStock(query),
    placeholderData: (previous) => previous,
  });
  const { data: summary } = useSparePartsSummary(true);

  const rows = data?.items ?? [];
  const total = data?.total ?? 0;
  const activeGroups = groups.filter((group) => !group.is_archived);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <dl className="flex flex-wrap gap-x-6 gap-y-1 text-sm" data-testid="spare-parts-summary">
          <div className="flex gap-2">
            <dt className="text-bambu-gray">{t('spareParts.stock.value')}</dt>
            <dd className="font-medium text-white tabular-nums">{summary ? formatMoney(summary.value, currency) : '–'}</dd>
          </div>
          <div className="flex gap-2">
            <dt className="text-bambu-gray">{t('spareParts.stock.usedCount')}</dt>
            <dd className="font-medium text-white tabular-nums">{summary?.used_count ?? '–'}</dd>
          </div>
          <div className="flex gap-2">
            <dt className="text-bambu-gray">{t('spareParts.stock.belowMinimum')}</dt>
            <dd className={`font-medium tabular-nums ${summary?.below_minimum ? 'text-amber-400' : 'text-white'}`}>
              {summary?.below_minimum ?? '–'}
            </dd>
          </div>
        </dl>
        {canWrite && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => setCounting(rows)} disabled={rows.length === 0}>
              <ClipboardCheck className="w-4 h-4" />
              {t('spareParts.stock.inventory')}
            </Button>
            <Button size="sm" onClick={() => setReceiptOpen(true)}>
              <PackagePlus className="w-4 h-4" />
              {t('spareParts.stock.receipt')}
            </Button>
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-64 max-w-full">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-bambu-gray" />
          <input
            type="search"
            value={search}
            aria-label={t('spareParts.stock.search')}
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
          {activeGroups.map((group) => (
            <option key={group.id} value={group.id}>
              {group.name}
            </option>
          ))}
        </Select>
        <label className="flex items-center gap-2 text-sm text-bambu-gray">
          <input type="checkbox" checked={belowMin} onChange={(e) => setBelowMin(e.target.checked)} className="accent-bambu-green" />
          {t('spareParts.stock.belowMinOnly')}
        </label>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className="px-4 py-3 font-medium">{t('spareParts.items.name')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.stock.group')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.stock.remaining')}</th>
                  <th className="px-4 py-3 font-medium">{t('spareParts.items.min')}</th>
                  <th className="px-4 py-3 font-medium text-right">{t('spareParts.stock.valueColumn')}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id} data-testid={`spare-part-stock-${row.id}`} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-tertiary/30">
                    <td className="px-4 py-3">
                      <Link to={`/maintenance/spare-parts/items/${row.id}`} className="text-white hover:text-bambu-green">
                        {row.name}
                      </Link>
                      {row.is_archived && <span className="ml-2 text-xs text-bambu-gray">{t('spareParts.archived')}</span>}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray">{row.group_name}</td>
                    <td className={`px-4 py-3 tabular-nums ${row.below_min ? 'text-amber-400' : 'text-white'}`}>
                      {remainingText(row, t)}
                      {row.below_min && <span className="ml-2 text-xs">{t('spareParts.stock.belowMinMark')}</span>}
                    </td>
                    <td className="px-4 py-3 text-bambu-gray tabular-nums">
                      {row.min_quantity ? formatQuantity(row.min_quantity) : '–'}
                    </td>
                    <td className="px-4 py-3 text-right text-white tabular-nums">{formatMoney(row.value, currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
            {!isLoading && rows.length === 0 && <p className="py-12 text-center text-bambu-gray">{t('spareParts.stock.empty')}</p>}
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

      {receiptOpen && <ReceiptModal groups={groups} onClose={() => setReceiptOpen(false)} />}
      {counting && <InventoryModal rows={counting} onClose={() => setCounting(null)} />}
    </div>
  );
}
