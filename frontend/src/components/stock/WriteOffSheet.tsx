import { useTranslation } from 'react-i18next';
import type { WriteOff } from '../../api/client';
import { DocumentHeader, DocumentLinesTable, DocumentSheet, DocumentSignatures } from './DocumentSheet';
import { documentDate } from './documentText';
import { orderCodeLabel } from '../projects/orderCode';

/**
 * The write-off act as paper (spec workshop-write-offs-and-manual-issue, item 17) — on the
 * white sheet of the stock documents, drawn only from the act's snapshot: the organisation,
 * the basis (an order, or the stock), the reason, the lines with their total, «Compiled by»
 * with the performer's name and «Approved by».
 */
export function WriteOffSheet({ act }: { act: WriteOff }) {
  const { t, i18n } = useTranslation();
  const s = act.supplier;
  const organisationBits = [
    s.address,
    s.phone,
    s.code && `${t('stock.dispatchNote.codeLabel')}: ${s.code}`,
  ].filter(Boolean) as string[];

  return (
    <DocumentSheet testId="write-off-sheet">
      <DocumentHeader
        heading={t('stock.writeOffAct.heading', { code: act.code })}
        dated={t('stock.dispatchNote.dated', { date: documentDate(act.created_at, i18n.language) })}
        organisation={s.name}
      />

      <div data-print-keep className="grid grid-cols-3 gap-4 mb-4">
        <div data-testid="write-off-organisation">
          <div className="text-xs text-gray-600">{t('stock.writeOffAct.organisation')}</div>
          <div className="font-semibold">{s.name || '–'}</div>
          {organisationBits.map((bit, i) => (
            <div key={i} className="text-gray-600">
              {bit}
            </div>
          ))}
        </div>
        <div>
          <div className="text-xs text-gray-600">{t('stock.dispatchNote.basis')}</div>
          <div className="font-semibold">
            {act.order_code
              ? t('stock.dispatchNote.basisOrder', {
                  code: orderCodeLabel(t, act.order_code, act.order_external_id),
                })
              : t('stock.writeOffAct.basisStock')}
          </div>
          {act.order_name && <div className="text-gray-600">{act.order_name}</div>}
        </div>
        <div>
          <div className="text-xs text-gray-600">{t('stock.writeOffAct.reason')}</div>
          <div className="font-semibold break-words">{act.note}</div>
        </div>
      </div>

      <DocumentLinesTable lines={act.lines} units={act.units} totalTestId="write-off-total" />

      <DocumentSignatures
        rows={[
          { label: t('stock.writeOffAct.compiledBy'), who: act.created_by_name ?? '' },
          { label: t('stock.writeOffAct.approvedBy'), who: '' },
        ]}
      />
    </DocumentSheet>
  );
}
