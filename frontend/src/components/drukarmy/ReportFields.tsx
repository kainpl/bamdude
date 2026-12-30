import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import { ExternalLink } from 'lucide-react';

import { CopyButton } from '../CopyButton';
import { BatchPhotos } from './BatchPhotos';
import { COMMENT_MAX, type ReportDraft } from './useReportDraft';

const HOW_TO_PACK = 'https://app.drukarmy.org.ua/school/pakuvannia-nadrukovanykh-vyrobiv';

/** What a report says beside its quantity and its waybill, and what to write on the parcel. */
export function ReportFields({ orderId, draft, quantity, waybill, requestId, code }: {
  orderId: number;
  draft: ReportDraft;
  quantity: number;
  /** The dispatch note's; without one PrintArmy gives its own number. */
  waybill: string;
  requestId: number;
  /** PrintArmy's code of the product, when it is known. */
  code: string | null;
}) {
  const { t } = useTranslation();
  const name = useId();
  const words = t('drukarmyShip.parcelWords', { request: requestId, code: code ?? '', count: quantity }).replace(/ {2,}/g, ' ');
  return (
    <div className="space-y-3 text-sm">
      <div role="radiogroup" aria-label={t('drukarmyShip.method')} className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="text-bambu-gray">{t('drukarmyShip.method')}</span>
        {(['np', 'datn'] as const).map((method) => (
          <label key={method} className="inline-flex items-center gap-2 text-white">
            <input
              type="radio"
              name={name}
              className="accent-bambu-green"
              checked={draft.method === method}
              onChange={() => draft.setMethod(method)}
            />
            {t(`drukarmyShip.${method}`)}
          </label>
        ))}
      </div>
      {draft.method === 'datn' && !waybill.trim() && <p className="text-bambu-gray-light">{t('drukarmyShip.slip')}</p>}
      <BatchPhotos orderId={orderId} draft={draft} />
      <label className="block space-y-1">
        <span className="text-bambu-gray">{t('drukarmyShip.comment')}</span>
        <textarea
          rows={2}
          value={draft.comment}
          maxLength={COMMENT_MAX}
          onChange={(event) => draft.setComment(event.target.value)}
          aria-label={t('drukarmyShip.comment')}
          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white"
        />
      </label>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 break-words">
          <span className="text-bambu-gray">{t('drukarmyShip.parcel')}: </span>
          <span className="text-white">{words}</span>
          <CopyButton value={words} titleKey="drukarmyShip.copyParcel" />
        </span>
        <a
          href={HOW_TO_PACK}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-bambu-green hover:underline"
        >
          {t('drukarmyShip.howToPack')}
          <ExternalLink className="w-3.5 h-3.5" />
        </a>
      </div>
    </div>
  );
}
