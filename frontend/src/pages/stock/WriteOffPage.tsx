import { Fragment } from 'react';
import type { ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronRight, Printer } from 'lucide-react';
import { ApiError, api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { Button } from '../../components/Button';
import { formatDateTime } from '../../utils/date';
import type { DateFormat, TimeFormat } from '../../utils/date';
import { WriteOffSheet } from '../../components/stock/WriteOffSheet';
import { LoadFailedNote } from '../../components/workshop/LoadFailedNote';
import { RefreshFailedNote } from '../../components/workshop/RefreshFailedNote';
import { SectionLink } from '../../components/workshop/SectionLink';
import { orderCodeLabel } from '../../components/projects/orderCode';
import { WorkshopPanel, WorkshopTableScroll } from '../../components/workshop/WorkshopPanel';
import { useUiPreferences } from '../../hooks/useUiPreferences';

/**
 * `/stock/write-offs/:id` — the write-off act (spec workshop-write-offs-and-manual-issue,
 * item 17): above the sheet, and not printed, the crumbs, the heading, the date and the
 * order (linked while it exists) and «Print». The sheet prints only when asked. An order's
 * act opens for the order's readers too; the way back is the stock's list only for a stock
 * reader.
 */
export function WriteOffPage() {
  const { t } = useTranslation();
  const { id } = useParams<{ id: string }>();
  const { hasPermission } = useAuth();
  const navigate = useNavigate();
  const actId = Number(id);
  const valid = Number.isInteger(actId) && actId > 0;
  const { data: act, error, isFetching, refetch } = useQuery({
    queryKey: ['stock-write-off', actId],
    queryFn: () => api.getWriteOff(actId),
    enabled: valid,
    retry: false,
  });
  const { data: settings } = useUiPreferences();
  const timeFormat = (settings?.time_format ?? 'system') as TimeFormat;
  const dateFormat = (settings?.date_format ?? 'system') as DateFormat;
  const wayBack = hasPermission('stock:read') ? (
    <Link to="/stock?tab=write-offs" className="text-sm text-bambu-green hover:underline">
      {t('stock.writeOffAct.backToList')}
    </Link>
  ) : (
    <button
      type="button"
      className="text-sm text-bambu-green hover:underline"
      onClick={() => (window.history.length > 1 ? navigate(-1) : navigate('/'))}
    >
      {t('common.back')}
    </button>
  );

  if (!act) {
    // A stock act opened by an order's reader: said, with the way back, never «could not load».
    if (error instanceof ApiError && error.code === 'workshop_read_required') {
      return (
        <div className="workshop p-4">
          <WorkshopPanel>
            <p className="mb-2 text-base font-semibold text-white">{t('stock.writeOffAct.restricted')}</p>
            {wayBack}
          </WorkshopPanel>
        </div>
      );
    }
    if (!valid || (error instanceof ApiError && error.status === 404)) {
      return (
        <div className="workshop p-4">
          <WorkshopPanel>
            <p className="mb-2 text-base font-semibold text-white">{t('stock.writeOffAct.notFound')}</p>
            {wayBack}
          </WorkshopPanel>
        </div>
      );
    }
    if (error) {
      return (
        <div className="workshop p-4">
          <LoadFailedNote message={t('stock.writeOffAct.loadError')} onRetry={() => refetch()} />
        </div>
      );
    }
    return (
      <div className="workshop p-4">
        <div role="status" aria-busy="true" className="space-y-4">
          <span className="sr-only">{t('common.loading')}</span>
          <div aria-hidden className="animate-pulse space-y-4">
            <div className="h-4 w-48 rounded bg-bambu-dark-tertiary" />
            <div className="h-8 w-80 rounded bg-bambu-dark-tertiary" />
            <div className="mx-auto h-96 max-w-[920px] rounded-xl bg-bambu-dark-secondary" />
          </div>
        </div>
      </div>
    );
  }

  const subtitle: ReactNode[] = [<span key="date">{formatDateTime(act.created_at, timeFormat, dateFormat)}</span>];
  if (act.order_code) {
    subtitle.push(
      act.project_id != null ? (
        <SectionLink key="order" to={`/projects/${act.project_id}`} className="text-bambu-green hover:underline">
          {orderCodeLabel(t, act.order_code, act.order_external_id)}
        </SectionLink>
      ) : (
        <span key="order">{orderCodeLabel(t, act.order_code, act.order_external_id)}</span>
      ),
    );
  }
  if (act.order_name) subtitle.push(<span key="name">{act.order_name}</span>);

  return (
    <div className="workshop p-4 print:p-0">
      <div className="print:hidden mb-4 space-y-2">
        <nav className="flex items-center gap-1 text-sm text-bambu-gray">
          <SectionLink to="/stock" className="hover:text-white transition-colors">
            {t('stock.page.title')}
          </SectionLink>
          <ChevronRight className="w-4 h-4" />
          <SectionLink to="/stock?tab=write-offs" className="hover:text-white transition-colors">
            {t('stock.tabs.writeOffs')}
          </SectionLink>
          <ChevronRight className="w-4 h-4" />
          <span className="text-white">{act.code}</span>
        </nav>
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div className="min-w-0 space-y-1">
            <h1 className="text-2xl font-semibold text-white break-words">{t('stock.writeOffAct.heading', { code: act.code })}</h1>
            <p className="text-sm text-bambu-gray">
              {subtitle.map((bit, i) => (
                <Fragment key={i}>
                  {i > 0 && ' · '}
                  {bit}
                </Fragment>
              ))}
            </p>
          </div>
          <Button onClick={() => window.print()}>
            <Printer className="w-4 h-4" />
            {t('stock.dispatchNote.print')}
          </Button>
        </div>
        {error && !isFetching && <RefreshFailedNote onRetry={() => void refetch()} />}
      </div>
      <WorkshopTableScroll label={t('stock.writeOffAct.heading', { code: act.code })}>
        <WriteOffSheet act={act} />
      </WorkshopTableScroll>
    </div>
  );
}
