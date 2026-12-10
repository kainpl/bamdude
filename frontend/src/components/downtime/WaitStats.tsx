/**
 * The waits block of the downtime statistics: for the statistics' own period and grouping — by
 * cause it is by reason, since a wait has a reason, not a cause — how many waits started, the
 * hours they cover and how long each printer stood in all, incidents and waits together. Every
 * figure is the server's (`downtime_stats.collect_waits`), the farm's total included: nothing is
 * summed or re-sorted here. An unknown figure is «–».
 */
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  api,
  type DowntimeStatsGrouping,
  type DowntimeWaitStatsGrouping,
  type DowntimeWaitStatsQuery,
  type DowntimeWaitStatsRow,
} from '../../api/client';
import { Card, CardContent } from '../Card';
import { formatQuantity } from '../spare-parts/stockFormat';

const CELL = 'px-4 py-3';
const NUMBER = `${CELL} text-right tabular-nums`;

interface Props {
  by: DowntimeStatsGrouping;
  dateFrom?: string;
  dateTo?: string;
}

function figure(value: number | null): string {
  return value === null ? '–' : formatQuantity(value);
}

export function WaitStats({ by, dateFrom, dateTo }: Props) {
  const { t } = useTranslation();
  const grouping: DowntimeWaitStatsGrouping = by === 'cause' ? 'reason' : by;
  const query: DowntimeWaitStatsQuery = { by: grouping, date_from: dateFrom, date_to: dateTo };
  const { data, isLoading } = useQuery({
    queryKey: ['downtime', 'waitStats', query],
    queryFn: () => api.getDowntimeWaitStats(query),
    placeholderData: (previous) => previous,
  });
  const rows = data?.rows ?? [];
  const keyColumn = {
    printer: t('downtime.stats.printer'),
    model: t('downtime.stats.model'),
    reason: t('downtime.waits.columns.reason'),
  }[grouping];
  const label = (row: DowntimeWaitStatsRow) =>
    grouping === 'reason' ? t(`downtime.waits.reasons.${row.label}`, { defaultValue: row.label }) : row.label;

  const cells = (row: DowntimeWaitStatsRow) => (
    <>
      <td className={NUMBER}>{row.waits}</td>
      <td className={NUMBER}>{figure(row.wait_hours)}</td>
      <td className={NUMBER}>{figure(row.stood_hours)}</td>
    </>
  );

  return (
    <section className="space-y-2" data-testid="downtime-wait-stats">
      <h2 className="text-lg font-semibold text-white">{t('downtime.waits.stats.title')}</h2>
      <Card>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                  <th className={`${CELL} font-medium`}>{keyColumn}</th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.waits.stats.waits')}</th>
                  <th className={`${NUMBER} font-medium`}>{t('downtime.waits.stats.hours')}</th>
                  <th className={`${NUMBER} font-medium`} data-hint={t('downtime.waits.stats.stoodHint')}>
                    {t('downtime.waits.stats.stood')}
                  </th>
                </tr>
              </thead>
              <tbody className="text-white">
                {rows.map((row, index) => (
                  <tr
                    key={`${row.key ?? 'none'}-${row.label}`}
                    data-testid={row.key === null ? `downtime-wait-stats-row-none-${index}` : `downtime-wait-stats-row-${row.key}`}
                    className="border-b border-bambu-dark-tertiary/50"
                  >
                    <td className={CELL}>{label(row)}</td>
                    {cells(row)}
                  </tr>
                ))}
              </tbody>
              {data && (
                <tfoot>
                  <tr data-testid="downtime-wait-stats-total" className="border-t border-bambu-dark-tertiary font-medium text-white">
                    <td className={CELL}>{data.total.label}</td>
                    {cells(data.total)}
                  </tr>
                </tfoot>
              )}
            </table>
            {isLoading && <p className="py-8 text-center text-bambu-gray">{t('common.loading')}</p>}
            {!isLoading && rows.length === 0 && <p className="py-8 text-center text-bambu-gray">{t('downtime.waits.stats.empty')}</p>}
          </div>
        </CardContent>
      </Card>
    </section>
  );
}
