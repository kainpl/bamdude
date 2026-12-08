import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FileText } from 'lucide-react';
import { api } from '../../api/client';
import type { WriteOffRow, WriteOffsParams } from '../../api/client';
import { formatDateTime } from '../../utils/date';
import type { DateFormat, TimeFormat } from '../../utils/date';
import { answeredEmpty, listState } from '../../utils/listState';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { PaginationBar } from '../PaginationBar';
import { SortableHeader } from '../SortableHeader';
import { CONFIG_ACCENT_CLASS, isNonStandardConfiguration, lineConfigLabel } from '../projects/lineConfigLabel';
import { orderCodeLabel } from '../projects/orderCode';
import { LoadFailedNote } from '../workshop/LoadFailedNote';
import { RefreshFailedNote } from '../workshop/RefreshFailedNote';
import { SectionLink } from '../workshop/SectionLink';
import { WorkshopPanel, WorkshopTableScroll } from '../workshop/WorkshopPanel';
import { StockTableSkeleton } from './StockTableSkeleton';

// One of PaginationBar's own sizes, so its select shows it.
const PER_PAGE = 24;

/** One server page of acts. The previous answer stays while the next loads — only the same
 *  order's (or, the stock tab, the farm's), never another order's under this one. */
function useWriteOffs(params: WriteOffsParams) {
  const owner = params.project_id ?? '';
  return useQuery({
    queryKey: ['stock-write-offs', params],
    queryFn: () => api.getWriteOffs(params),
    placeholderData: (previous, previousQuery) =>
      previousQuery && ((previousQuery.queryKey[1] as WriteOffsParams).project_id ?? '') === owner ? previous : undefined,
  });
}

/** What an act wrote off, as the dispatch notes say it: a product with its configuration
 *  beside it (the standard is not written), or a part «for» its product; «+N more» counts the
 *  act's lines, not the summary's. */
function WhatWentOff({ act }: { act: WriteOffRow }) {
  const { t } = useTranslation();
  const more = act.lines_count - act.summary.length;
  return (
    <>
      {act.summary.map((line, i) => {
        if (line.part_name) {
          return (
            <span key={i} className="block">
              {`${t('stock.notes.partOf', { part: line.part_name, product: line.product_name })} × ${line.quantity}`}
            </span>
          );
        }
        const caption = isNonStandardConfiguration(line.configuration)
          ? lineConfigLabel(line.configuration ?? undefined, 'product', t)
          : '';
        return (
          <span key={i} className="block">
            {line.product_name}
            {caption && (
              <>
                {' '}
                <span className={CONFIG_ACCENT_CLASS}>{caption}</span>
              </>
            )}
            {` × ${line.quantity}`}
          </span>
        );
      })}
      {more > 0 && <span className="block text-xs text-bambu-gray">{t('stock.notes.more', { count: more })}</span>}
    </>
  );
}

/**
 * The write-off acts (spec workshop-write-offs-and-manual-issue, item 16) — one list for the
 * stock's tab and an order's section: the server's page, sorted by the server, what the read
 * said by the key on screen (`listState`), the page bar under the rows. The place owns its
 * state and says what an empty answer means.
 */
export function WriteOffsList({
  params,
  sort,
  onSortChange,
  perPage,
  onPageChange,
  onPerPageChange,
  hideOrder = false,
  empty,
}: {
  params: WriteOffsParams;
  sort: string;
  onSortChange: (sortBy: string) => void;
  perPage: number;
  onPageChange: (page: number) => void;
  onPerPageChange: (perPage: number) => void;
  hideOrder?: boolean;
  empty: ReactNode;
}) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const timeFormat = (settings?.time_format ?? 'system') as TimeFormat;
  const dateFormat = (settings?.date_format ?? 'system') as DateFormat;
  const { data, isError, isPlaceholderData, refetch } = useWriteOffs(params);
  const state = listState({ data, isError, isPlaceholderData });
  const emptyAnswer = answeredEmpty(state, data);
  // Only an answer of THIS key knows how many pages there are now.
  const meta = data && !isPlaceholderData ? data.meta : undefined;
  useEffect(() => {
    if (meta && meta.last_page >= 1 && params.page > meta.last_page) onPageChange(meta.last_page);
  }, [meta, params.page, onPageChange]);
  const plain = (label: string) => <th className="font-normal p-2 text-left">{label}</th>;

  return (
    <>
      {state === 'loading' && <StockTableSkeleton tab="notes" />}
      {state === 'failed' && <LoadFailedNote message={t('stock.writeOffs.error')} onRetry={() => refetch()} />}
      {state === 'refresh-failed' && <RefreshFailedNote onRetry={() => void refetch()} />}
      {emptyAnswer && empty}
      {data && !emptyAnswer && (
        <div aria-busy={isPlaceholderData} className={`transition-opacity ${isPlaceholderData ? 'opacity-60' : ''}`}>
          <WorkshopPanel
            flush
            footer={
              <PaginationBar
                page={data.meta.current_page}
                totalPages={data.meta.last_page}
                perPage={perPage}
                total={data.meta.total}
                onPageChange={onPageChange}
                onPerPageChange={onPerPageChange}
                items={t('stock.writeOffs.items')}
                variant="card"
              />
            }
          >
            <WorkshopTableScroll label={t('stock.tabs.writeOffs')}>
              <table className="w-full text-sm">
                <thead className="text-xs text-bambu-gray bg-bambu-dark-secondary">
                  <tr>
                    <SortableHeader sortKey="code" label={t('stock.writeOffs.code')} sort={sort} onSort={onSortChange} descFirst />
                    <SortableHeader sortKey="created" label={t('stock.writeOffs.date')} sort={sort} onSort={onSortChange} descFirst />
                    {plain(t('stock.writeOffs.reason'))}
                    {!hideOrder && plain(t('stock.writeOffs.order'))}
                    {plain(t('stock.writeOffs.what'))}
                    <SortableHeader
                      sortKey="units"
                      label={t('stock.writeOffs.units')}
                      sort={sort}
                      onSort={onSortChange}
                      descFirst
                      align="right"
                    />
                    {plain(t('stock.writeOffs.by'))}
                    <th className="p-2" aria-label={t('common.actions')} />
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((act) => (
                    <tr key={act.id} className="border-t border-bambu-dark-tertiary text-white align-top" data-testid={`write-off-${act.id}`}>
                      <td className="p-2 whitespace-nowrap">
                        <Link to={`/stock/write-offs/${act.id}`} className="text-bambu-green hover:underline">
                          {act.code}
                        </Link>
                      </td>
                      <td className="p-2 whitespace-nowrap text-bambu-gray">
                        <small className="text-xs">{formatDateTime(act.created_at, timeFormat, dateFormat)}</small>
                      </td>
                      <td className="p-2 max-w-[16rem] break-words">{act.note}</td>
                      {!hideOrder && (
                        <td className="p-2 whitespace-nowrap">
                          {act.project_id != null && act.order_code ? (
                            // A long external ID is cut at its end and read whole in the title.
                            <SectionLink
                              to={`/projects/${act.project_id}`}
                              className="block max-w-[14rem] truncate hover:underline"
                              data-hint={act.order_external_id ? orderCodeLabel(t, act.order_code, act.order_external_id) : undefined}
                            >
                              {orderCodeLabel(t, act.order_code, act.order_external_id)}
                            </SectionLink>
                          ) : (
                            <small className="text-xs text-bambu-gray">
                              {act.order_code
                                ? orderCodeLabel(t, act.order_code, act.order_external_id)
                                : t('stock.writeOffs.noOrder')}
                            </small>
                          )}
                        </td>
                      )}
                      <td className="p-2">
                        <WhatWentOff act={act} />
                      </td>
                      <td className="p-2 text-right tabular-nums">{act.units}</td>
                      <td className="p-2 text-bambu-gray">{act.created_by_name ?? ''}</td>
                      <td className="p-2 text-right">
                        <Link
                          to={`/stock/write-offs/${act.id}`}
                          className="inline-flex text-bambu-gray hover:text-white"
                          aria-label={t('stock.writeOffAct.heading', { code: act.code })}
                        >
                          <FileText className="w-4 h-4" />
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </WorkshopTableScroll>
          </WorkshopPanel>
        </div>
      )}
    </>
  );
}

/** An order's write-off acts — under a heading, drawn only when the order has any. */
export function WriteOffsSection({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(PER_PAGE);
  const [sort, setSort] = useState('created-desc');
  const params: WriteOffsParams = { project_id: projectId, sort_by: sort, page, per_page: perPage };
  // The same key the list reads — one request — asked here to know whether to draw at all.
  const probe = useWriteOffs(params);
  const probeState = listState({ data: probe.data, isError: probe.isError, isPlaceholderData: probe.isPlaceholderData });
  if (probeState === 'loading' || probeState === 'empty') return null;
  return (
    <section className="space-y-3" data-testid="write-offs-section">
      <h2 className="text-lg font-medium text-white">{t('stock.writeOffs.orderTitle')}</h2>
      <WriteOffsList
        params={params}
        sort={sort}
        onSortChange={(next) => {
          setSort(next);
          setPage(1);
        }}
        perPage={perPage}
        onPageChange={setPage}
        onPerPageChange={(n) => {
          setPerPage(n);
          setPage(1);
        }}
        hideOrder
        empty={null}
      />
    </section>
  );
}
