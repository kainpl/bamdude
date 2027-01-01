import { useTranslation } from 'react-i18next';
import type { DispatchNote } from '../../api/client';
import { DocumentHeader, DocumentLinesTable, DocumentSheet, DocumentSignatures } from './DocumentSheet';
import { documentDate } from './documentText';
import { orderCodeLabel } from '../projects/orderCode';

/**
 * The dispatch note as paper (spec workshop-dispatch-notes, rule 19) — on the white sheet
 * of the stock documents (`DocumentSheet`), drawn only from the snapshot: the supplier, the
 * recipient and the basis, the lines, the note and two signatures (E12 J06).
 */
export function DispatchNoteSheet({ note }: { note: DispatchNote }) {
  const { t, i18n } = useTranslation();
  const s = note.supplier;
  const supplierBits = [
    s.address,
    s.phone,
    s.code && `${t('stock.dispatchNote.codeLabel')}: ${s.code}`,
    s.iban && `${t('stock.dispatchNote.iban')}: ${s.iban}`,
  ].filter(Boolean) as string[];
  const recipientBits = [note.recipient_name, note.recipient_phone].filter(Boolean).join(' · ');
  const deliveryBits = [note.delivery_method, note.delivery_details].filter(Boolean).join(' · ');

  return (
    <DocumentSheet testId="dispatch-note-sheet">
      <DocumentHeader
        heading={t('stock.dispatchNote.heading', { code: note.code })}
        dated={t('stock.dispatchNote.dated', { date: documentDate(note.created_at, i18n.language) })}
        organisation={s.name}
      />

      <div data-print-keep className="grid grid-cols-3 gap-4 mb-4">
        <div data-testid="dispatch-note-supplier">
          <div className="text-xs text-gray-600">{t('stock.dispatchNote.supplier')}</div>
          <div className="font-semibold">{s.name || '–'}</div>
          {supplierBits.map((bit, i) => (
            <div key={i} className="text-gray-600">
              {bit}
            </div>
          ))}
        </div>
        <div>
          <div className="text-xs text-gray-600">{t('stock.dispatchNote.recipient')}</div>
          <div className="font-semibold">{note.customer_name || '–'}</div>
          {recipientBits && <div className="text-gray-600">{recipientBits}</div>}
          {deliveryBits && <div className="text-gray-600">{deliveryBits}</div>}
          {note.waybill && (
            <div className="text-gray-600">{t('stock.dispatchNote.waybill', { waybill: note.waybill })}</div>
          )}
        </div>
        <div>
          <div className="text-xs text-gray-600">{t('stock.dispatchNote.basis')}</div>
          <div className="font-semibold">
            {note.order_code
              ? // «Order OR-0042 (12345)» — the bare code without an external ID (spec
                // workshop-variant-order-and-order-external-id, rule 10).
                t('stock.dispatchNote.basisOrder', {
                  code: orderCodeLabel(t, note.order_code, note.order_external_id),
                })
              : t('stock.dispatchNote.basisStock')}
          </div>
          {note.order_name && <div className="text-gray-600">{note.order_name}</div>}
        </div>
      </div>

      {note.packing?.groups.map((box, index) => (
        <p className="text-sm" key={index}>
          {box.name} · {box.length_mm / 10} × {box.width_mm / 10} × {box.height_mm / 10} {t('packing.cm')}
          {' · '}{box.count} × {box.gross_g / 1000} {t('packing.kg')}
        </p>
      ))}
      <DocumentLinesTable lines={note.lines} units={note.units} totalTestId="dispatch-note-total" />

      {note.note && <p className="mt-4 text-gray-600">{note.note}</p>}

      <DocumentSignatures
        rows={[
          { label: t('stock.dispatchNote.issuedBy'), who: note.created_by_name ?? '' },
          { label: t('stock.dispatchNote.receivedBy'), who: '' },
        ]}
      />
    </DocumentSheet>
  );
}
