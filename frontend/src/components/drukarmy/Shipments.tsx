import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrder, type DrukArmyShipment } from '../../api/client';
import { formatDateTime } from '../../utils/date';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { ConfirmModal } from '../ConfirmModal';
import { CopyButton } from '../CopyButton';
import { WaybillEditor } from '../stock/WaybillEditor';
import { SectionLink } from '../workshop/SectionLink';
import { BatchPhotoList } from './BatchPhotoList';
import { goesNow } from './parcels';
import { ReportDialog } from './ReportDialog';
import { useParcelWords } from './requestText';
import type { SiteParcel } from './useShipReport';
import { ParcelDocuments } from './ParcelDocuments';

/** Only an explicit press reads PrintArmy. Keep the PDF out of the query cache. */
function ParcelSticker({ reportId }: { reportId: number }) {
  const { t } = useTranslation();
  const [url, setUrl] = useState<string>();
  const { data, mutate, isPending, isError } = useMutation({
    mutationFn: () => api.drukarmySticker(reportId),
    gcTime: 0,
    retry: false,
  });
  useEffect(() => {
    if (!data) return;
    const link = URL.createObjectURL(data);
    setUrl(link);
    return () => URL.revokeObjectURL(link);
  }, [data]);

  if (url) return (
    <span className="inline-flex items-center gap-3 text-sm text-bambu-green">
      <a href={url} target="_blank" rel="noopener noreferrer" className="underline">{t('drukarmyShip.openSticker')}</a>
      <a href={url} download={`parcel-${reportId}.pdf`} className="underline">{t('common.download')}</a>
    </span>
  );
  return (
    <>
      <Button size="sm" variant="secondary" disabled={isPending} onClick={() => mutate()}>
        {isPending && <Loader2 className="h-4 w-4 animate-spin" />}
        {t('drukarmyShip.sticker')}
      </Button>
      {isError && <span role="alert" className="text-sm text-amber-700 dark:text-amber-400">{t('drukarmyShip.stickerError')}</span>}
    </>
  );
}

/** The order the parcels are of; without one only their reports are seen to. */
interface Of {
  orderId: number;
  block: DrukArmyOrder;
  /** Opens the window that issues the order's goods, for the parcel reported on the site. */
  onIssue: (there: SiteParcel) => void;
}

/** The parcels of a take: where each stands, why its report does not go, and what this reader may do about it. */
export function Shipments({ shipments, of }: { shipments: DrukArmyShipment[]; of?: Of }) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState<DrukArmyShipment | null>(null);
  if (shipments.length === 0) return null;
  return (
    <>
      <ul aria-label={t('drukarmyShip.parcels')} className="divide-y divide-bambu-dark-tertiary">
        {shipments.map((one) => (
          <Parcel key={one.issue_id === null ? `report ${one.report_id}` : `note ${one.issue_id}`} parcel={one} of={of} onEdit={() => setEditing(one)} />
        ))}
      </ul>
      {editing && of?.block.shipping && (
        <ReportDialog orderId={of.orderId} shipment={editing} block={of.block} shipping={of.block.shipping} onClose={() => setEditing(null)} />
      )}
    </>
  );
}

/** How a parcel's report stands, in words; null – it is there and there is nothing to add. */
function useReportWords(held: boolean) {
  const { t } = useTranslation();
  /** By what a person finds a report on the site; "" – nothing is known of it. */
  const named = ({ code, waybill, made_at }: NonNullable<DrukArmyShipment['asks']>) => {
    const number = waybill !== code && waybill && t('drukarmyShip.askingWaybill', { waybill });
    return [code, number, formatDateTime(made_at)].filter(Boolean).join(', ');
  };
  return ({ issue_id, quantity, state, reason, asks, waiting_for_waybill }: DrukArmyShipment): string | null => {
    switch (state) {
      case 'none':
        return t('drukarmyShip.notReported');
      case 'asking': {
        const report = asks && named(asks);
        return report ? t('drukarmyShip.askingOf', { count: quantity, report }) : t('drukarmyShip.asking', { count: quantity });
      }
      case 'refused':
        return t('drukarmyShip.refused', { reason });
      case 'waiting':
        if (waiting_for_waybill) return t('drukarmyShip.progress.waybill');
        if (held) return [t('drukarmyShip.notSent'), reason].filter(Boolean).join(' ');
        return reason ? t('drukarmyShip.progress.later', { reason }) : t('drukarmyShip.onItsWay');
      case 'there':
        if (issue_id === null) return t('drukarmyShip.noNote');
        return reason && t('drukarmyShip.waybillRefused', { reason });
    }
  };
}

function Parcel({ parcel, of, onEdit }: { parcel: DrukArmyShipment; of?: Of; onEdit: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const parcelWords = useParcelWords();
  const held = of?.block.sync_held ?? false;
  const words = useReportWords(held)(parcel);
  const [dropping, setDropping] = useState(false);
  const refresh = () => {
    invalidateOrderViews(queryClient);
    void queryClient.invalidateQueries({ queryKey: ['drukarmyTakes'] });
  };
  const press = useMutation({
    mutationFn: (act: () => Promise<void>) => act(),
    onSuccess: () => setDropping(false),
    // Refused too: the report may have gone meanwhile.
    onSettled: refresh,
  });
  const { report_id: reportId, issue_id: issueId, asks, actions, quantity, code, waybill, waybill_there: waybillThere } = parcel;
  const number = waybill?.replace(/[ .-]/g, '');
  const stickerNumber = !held && !waybillThere && number && /^\d{14}$/.test(number) ? number : null;
  const button = (label: string, run: () => void) => (
    <Button key={label} size="sm" variant="secondary" onClick={run} disabled={press.isPending}>{label}</Button>
  );
  const presses = (label: string, act: () => Promise<void>) => button(label, () => press.mutate(act));
  const drop = () => api.drukarmyReportDrop(reportId!);
  const shown = {
    waybill: () => null, // beside the number itself
    report: () => button(t('drukarmyShip.action.report'), onEdit),
    change: () => button(t('drukarmyShip.action.change'), onEdit),
    retry: () => presses(t('common.retry'), () => api.drukarmyReportRetry(reportId!)),
    without_waybill: () => presses(t('drukarmyShip.action.withoutWaybill'), () => api.drukarmyReportWithoutWaybill(reportId!)),
    // Of an order's note a report can be made again.
    drop: () => (of ? presses(t('drukarmyShip.action.drop'), drop) : button(t('drukarmyShip.action.drop'), () => { press.reset(); setDropping(true); })),
    answer: () =>
      ([true, false] as const).map((same) =>
        presses(t(same ? 'drukarmyShip.action.same' : 'drukarmyShip.action.other'), () =>
          api.drukarmyReportAnswer(reportId!, { site_report: asks!.number, same }),
        ),
      ),
    issue: () => of && button(t('drukarmyShip.action.issue'), () => of.onIssue({ report_id: reportId!, quantity, waybill_there: waybillThere })),
    note: () =>
      parcel.may_be.map((note) =>
        presses(t('drukarmyShip.action.note', { code: note.issue_code }), () => api.drukarmyReportNote(reportId!, note.issue_id)),
      ),
  };
  const theirWords = (kind: 'parcelState' | 'quality', key: string | null) =>
    key && <span>{t(`drukarmyShip.${kind}.${key}`, { defaultValue: key.replace(/_/g, ' ') })}</span>;
  const refused = press.error && <p role="alert" className="text-red-600 dark:text-red-400">{press.error.message}</p>;
  const todo = actions.filter((action) => action !== 'waybill');
  return (
    <li data-testid="parcel" className="space-y-2 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-bambu-gray-light">
        {issueId !== null ? (
          <SectionLink to={`/stock/dispatch-notes/${issueId}`} className="text-bambu-green hover:underline">{parcel.issue_code}</SectionLink>
        ) : (
          <span className="text-white">{t('drukarmyShip.onSite')}</span>
        )}
        <span className="text-white">{t('drukarmyShip.quantity', { count: quantity })}</span>
        {parcel.quantity_there !== null && (
          <span className="text-amber-700 dark:text-amber-400">{t('drukarmyShip.quantityThere', { count: parcel.quantity_there })}</span>
        )}
        {issueId !== null ? (
          <WaybillEditor
            noteId={issueId}
            waybill={waybill}
            canEdit={actions.includes('waybill')}
            addLabel={t('drukarmyShip.addWaybill')}
            onSaved={refresh}
          />
        ) : (
          waybillThere && <span className="text-xs text-bambu-gray tabular-nums">{t('stock.dispatchNote.waybill', { waybill: waybillThere })}</span>
        )}
        {issueId !== null && waybillThere && (
          <span className="text-amber-700 dark:text-amber-400">{t('drukarmyShip.waybillThere', { waybill: waybillThere })}</span>
        )}
        {theirWords('parcelState', parcel.parcel)}
        {theirWords('quality', parcel.quality)}
        {parcel.rejected > 0 && <span>{t('drukarmyShip.rejected', { count: parcel.rejected })}</span>}
        {code && code !== waybill && (
          <span className="inline-flex items-center tabular-nums">
            {code}
            <CopyButton value={code} titleKey="drukarmyShip.progress.copy" />
          </span>
        )}
        {of?.block.shipping && (
          <span className="inline-flex items-center text-xs text-bambu-gray">
            {t('drukarmyShip.parcel')}
            <CopyButton value={parcelWords(of.block.request_id, of.block.shipping.product_code, quantity)} titleKey="drukarmyShip.copyParcel" />
          </span>
        )}
      </div>
      {words && (
        <p className={`flex items-start gap-2 ${parcel.state === 'none' || (goesNow(parcel) && !held) ? 'text-bambu-gray' : 'text-amber-700 dark:text-amber-400'}`}>
          {goesNow(parcel) && !held && <Loader2 className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin" />}
          <span className="min-w-0 break-words">{words}</span>
        </p>
      )}
      {of?.block.shipping && !held && parcel.state === 'there' && parcel.method === 'np'
        && reportId !== null && issueId !== null && stickerNumber && (
        <ParcelSticker key={`${reportId}-${waybill}`} reportId={reportId} />
      )}
      {of?.block.shipping && reportId !== null && issueId !== null && parcel.method === 'np' && parcel.state === 'there' && (
        <ParcelDocuments key={`${reportId}-${waybill}-${waybillThere}`} reportId={reportId}
          waybill={stickerNumber} />
      )}
      {todo.length > 0 && <div className="flex flex-wrap gap-2">{todo.map((action) => shown[action]())}</div>}
      <BatchPhotoList photos={parcel.photos} canDelete={Boolean(of?.block.shipping)} />
      {!dropping && refused}
      {dropping && (
        <ConfirmModal
          variant="danger"
          title={t('drukarmyShip.dropTitle')}
          message={t('drukarmyShip.dropBody')}
          confirmText={t('drukarmyShip.action.drop')}
          cancelText={t('drukarmyShip.dropNo')}
          isLoading={press.isPending}
          onConfirm={() => press.mutate(drop)}
          onCancel={() => setDropping(false)}
        >
          {refused}
        </ConfirmModal>
      )}
    </li>
  );
}
