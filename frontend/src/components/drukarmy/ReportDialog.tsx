import { useId, useMemo, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api, WAYBILL_MAX, type DrukArmyMethod, type DrukArmyOrder, type DrukArmyShipment, type DrukArmyShipping } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { ReportFields } from './ReportFields';
import { useReportDraft } from './useReportDraft';

const isWay = (method: string | null): method is DrukArmyMethod => method === 'np' || method === 'datn';

/**
 * The report of a dispatch note that is there already: a first one, or one that did not go, said anew. How many
 * units it is of is the note's to say. `shipment` is as it stood when the window opened: what becomes of the
 * parcel meanwhile takes nothing typed away, and the server says so on the press.
 */
export function ReportDialog({ orderId, shipment, block, shipping, onClose }: {
  orderId: number;
  shipment: DrukArmyShipment;
  block: DrukArmyOrder;
  shipping: DrukArmyShipping;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const sent = useRef(false);
  const titleId = useId();
  const { report_id: reportId, issue_id: issueId, photos: own } = shipment;
  const first = reportId === null;
  const photos = useMemo(
    () => [...own, ...block.photos.filter(({ id }) => own.every((photo) => photo.id !== id))],
    [own, block.photos],
  );
  const draft = useReportDraft(photos, {
    method: isWay(shipment.method) ? shipment.method : shipping.method,
    chosen: first ? null : own.map(({ id }) => id),
    comment: shipment.comment ?? '',
  });
  const noted = shipment.waybill ?? '';
  const [waybill, setWaybill] = useState(noted);
  const send = useMutation<unknown, Error>({
    mutationFn: () => {
      if (reportId === null) return api.drukarmyReport(orderId, { issue_id: issueId!, ...draft.body });
      const written = waybill.trim();
      return api.drukarmyReportChange(reportId, { ...draft.body, ...(written !== noted && { waybill: written || null }) });
    },
    onSuccess: onClose,
    onSettled: () => {
      sent.current = false;
      invalidateOrderViews(queryClient);
    },
  });
  const count = t('drukarmyShip.quantity', { count: shipment.quantity });
  return (
    <WorkshopDialog
      onClose={onClose}
      title={<span id={titleId}>{t(first ? 'drukarmyShip.reportTitle' : 'drukarmyShip.changeTitle')}</span>}
      subtitle={[shipment.issue_code, count, first && noted && t('stock.dispatchNote.waybill', { waybill: noted })].filter(Boolean).join(' · ')}
      pending={send.isPending}
      error={send.error?.message}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={send.isPending}>{t('common.cancel')}</Button>
          <Button
            disabled={!draft.ready || send.isPending}
            onClick={() => {
              if (sent.current) return;
              sent.current = true;
              send.mutate();
            }}
          >
            {t('drukarmyShip.submit')}
            {send.isPending && '…'}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        {!block.mine && block.taken_by && (
          <p className="text-bambu-gray-light">{t('drukarmyShip.inNameOf', { name: block.taken_by })}</p>
        )}
        {!first && (
          <label className="block space-y-1">
            <span className="text-bambu-gray">{t('orders.fulfil.waybill')}</span>
            <input
              value={waybill}
              maxLength={WAYBILL_MAX}
              onChange={(event) => setWaybill(event.target.value)}
              className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white tabular-nums"
            />
          </label>
        )}
        <ReportFields
          orderId={orderId}
          draft={draft}
          quantity={shipment.quantity}
          waybill={waybill}
          requestId={block.request_id}
          code={shipping.product_code}
        />
      </div>
    </WorkshopDialog>
  );
}
