/**
 * The downtime statistics tab: for a period (local dates; empty = all time) and a grouping — by
 * printer, by model, by cause — the failures, the downtime and the planned part of it, the mean
 * repair (MTTR), the print hours and the print hours per failure (MTBF), and, for a caller who may
 * see the stock's money, the repair cost. Every figure is the server's (`services/downtime_stats`),
 * the farm's total included: the page never sums or re-sorts its rows. An unknown figure is «–».
 * Under the table the waits block (`WaitStats`) shows the waits for the same period and grouping.
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type DowntimeStatsGrouping, type DowntimeStatsQuery, type DowntimeStatsRow } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { Card, CardContent } from '../Card';
import { Select } from '../Select';
import { formatQuantity } from '../spare-parts/stockFormat';
import { DATE_FIELD } from './period';
import { WaitStats } from './WaitStats';

const CELL = 'px-4 py-3';
const NUMBER = `${CELL} text-right tabular-nums`;

/** An hours figure as the server rounded it, or «–» when it is unknown. */
function figure(value: number | null): string {
  return value === null ? '–' : formatQuantity(value);
}

function rowTestId(row: DowntimeStatsRow, index: number): string {
  return row.key === null ? `downtime-stats-row-none-${index}` : `downtime-stats-row-${row.key}`;
}

export function DowntimeStats() {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const currency = settings?.currency;
  const [by, setBy] = useState<DowntimeStatsGrouping>('printer');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');

  const query: DowntimeStatsQuery = { by, date_from: from || undefined, date_to: to || undefined };
  const { data, isLoading } = useQuery({
    queryKey: ['downtime', 'stats', query],
    queryFn: () => api.getDowntimeStats(query),
    placeholderData: (previous) => previous,
  });
  const rows = data?.rows ?? [];
  // The server sends the cost on every row or on none: none = the caller may not see the stock's money.
  const showCost = data?.total.repair_cost != null;
  const keyColumn = { printer: t('downtime.stats.printer'), model: t('downtime.stats.model'), cause: t('downtime.stats.cause') }[by];

  const cells = (row: DowntimeStatsRow) => (
    <>
      <td className={NUMBER}>{row.failures}</td>
      <td className={NUMBER}>{figure(row.downtime_hours)}</td>
      <td className={NUMBER}>{figure(row.planned_hours)}</td>
      <td className={NUMBER}>{figure(row.mttr_hours)}</td>
      <td className={NUMBER}>{figure(row.print_hours)}</td>
      <td className={NUMBER}>{figure(row.mtbf_hours)}</td>
      {showCost && <td className={NUMBER}>{row.repair_cost === null ? '–' : formatMoney(row.repair_cost, currency)}</td>}
    </>
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <Select
          size="sm"
          aria-label={t('downtime.stats.by')}
          className="min-w-0"
          value={by}
          onChange={(e) => setBy(e.target.value as DowntimeStatsGrouping)}
        >
          <option value="printer">{t('downtime.stats.byPrinter')}</option>
          <option value="model">{t('downtime.stats.byModel')}</option>
          <option value="cause">{t('downtime.stats.byCause')}</option>
        </Select>
        <label className="flex items-center gap-2 text-sm text-bambu-gray">
          {t('downtime.stats.from')}
          <input type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} className={DATE_FIELD} />
        </label>
        <label className="flex items-center gap-2 text-sm text-bambu-gray">
          {t('downtime.stats.to')}
          <input type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} className={DATE_FIELD} />
        </label>
      </div>

      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className={`${CELL} font-medium`}>{keyColumn}</th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.stats.failures')}</th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.stats.downtime')}</th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.stats.planned')}</th>
                  <th className={`${NUMBER} font-medium`} data-hint={t('downtime.stats.mttrHint')}>
                    {t('downtime.stats.mttr')}
                  </th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.stats.printHours')}</th>
                  <th className={`${NUMBER} font-medium`} data-hint={t('downtime.stats.mtbfHint')}>
                    {t('downtime.stats.mtbf')}
                  </th>
                  {showCost && <th className={`${NUMBER} font-medium`}>{t('downtime.stats.repairCost')}</th>}
                </tr>
              </thead>
              <tbody className="text-white">
                {rows.map((row, index) => (
                  <tr
                    key={`${row.key ?? 'none'}-${row.label}`}
                    data-testid={rowTestId(row, index)}
                    className="border-b border-bambu-dark-tertiary/50"
                  >
                    <td className={CELL}>{row.label}</td>
                    {cells(row)}
                  </tr>
                ))}
              </tbody>
              {data && (
                <tfoot>
                  <tr data-testid="downtime-stats-total" className="border-t border-bambu-dark-tertiary font-medium text-white">
                    <td className={CELL}>{data.total.label}</td>
                    {cells(data.total)}
                  </tr>
                </tfoot>
              )}
            </table>
            {isLoading && <p className="py-12 text-center text-bambu-gray">{t('common.loading')}</p>}
            {!isLoading && rows.length === 0 && <p className="py-8 text-center text-bambu-gray">{t('downtime.stats.empty')}</p>}
          </div>
        </CardContent>
      </Card>

      <WaitStats by={by} dateFrom={from || undefined} dateTo={to || undefined} />
    </div>
  );
}
