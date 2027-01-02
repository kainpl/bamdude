import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import type { DrukArmyOrder } from '../../api/client';
import { CopyButton } from '../CopyButton';
import { orderBlockQuery } from './orderBlock';

/** Our own server is asked, and only until the first answer of PrintArmy. */
const POLL_MS = 2000;

const parcelOf = (block: DrukArmyOrder | null | undefined, reportId: number) =>
  block?.shipments.find(({ report_id }) => report_id === reportId);

/** What becomes of the report of a dispatch note just made. Nobody has to wait for it: it goes by itself. */
export function ReportProgress({ orderId, reportId }: { orderId: number; reportId: number }) {
  const { t } = useTranslation();
  const { data } = useQuery({
    ...orderBlockQuery(orderId),
    staleTime: 0,
    refetchInterval: ({ state }) => {
      const parcel = parcelOf(state.data, reportId);
      return !parcel || (parcel.state === 'waiting' && !parcel.waiting_for_waybill && parcel.reason === null) ? POLL_MS : false;
    },
  });
  const parcel = parcelOf(data, reportId);
  const { code = null, reason = null } = parcel ?? {};
  if (parcel?.state === 'there') {
    // Without a waybill PrintArmy's own number is the parcel's.
    const slip = parcel.method === 'datn' && code !== null && (parcel.waybill ?? code) === code;
    return (
      <div className="space-y-1 text-sm">
        <p className="flex flex-wrap items-center text-white">
          <span role="status">{t('drukarmyShip.progress.there', { code: code ?? '' })}</span>
          {code && <CopyButton value={code} titleKey="drukarmyShip.progress.copy" />}
        </p>
        {slip && <p className="text-bambu-gray-light">{t('drukarmyShip.progress.slip')}</p>}
      </div>
    );
  }
  if (parcel?.waiting_for_waybill) {
    return <p role="status" className="text-sm text-amber-700 dark:text-amber-400">{t('drukarmyShip.progress.waybill')}</p>;
  }
  const words =
    parcel?.state === 'refused' ? t('drukarmyShip.progress.refused', { reason })
      : parcel?.state === 'asking' ? t('drukarmyShip.progress.asking')
        : reason ? t('drukarmyShip.progress.later', { reason }) : null;
  return (
    <p role="status" className={`flex items-start gap-2 text-sm ${words ? 'text-amber-700 dark:text-amber-400' : 'text-bambu-gray'}`}>
      {!words && <Loader2 className="mt-0.5 w-3.5 h-3.5 shrink-0 animate-spin" />}
      {words ?? t('drukarmyShip.progress.sending')}
    </p>
  );
}
