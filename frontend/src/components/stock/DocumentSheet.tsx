import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { DispatchNoteLine } from '../../api/client';
import { SectionLink } from '../workshop/SectionLink';
import { configurationText } from './documentText';

const CELL = 'border border-gray-400 px-2 py-1.5';

/**
 * The paper of a stock document — a dispatch note, a write-off act. ⚠️ The ONE place in the
 * app with colours of its own: a white sheet in any theme, on screen and in print — the
 * owner's decision (WS-12, decision 3). `data-print-sheet` is what the print stylesheet
 * (`index.css`) keeps when everything else is hidden; what carries `data-print-keep` — the
 * header, the parties, the signatures — stays whole on paper (E12 J06).
 */
export function DocumentSheet({ testId, children }: { testId: string; children: ReactNode }) {
  return (
    <article
      data-testid={testId}
      data-print-sheet
      className="mx-auto min-w-[720px] max-w-[920px] rounded-xl bg-white p-8 text-sm text-gray-900 shadow-lg print:min-w-0 print:max-w-none print:rounded-none print:p-0 print:shadow-none"
    >
      {children}
    </article>
  );
}

/** The heading line: the document's name and date, the organisation on the right. */
export function DocumentHeader({ heading, dated, organisation }: { heading: string; dated: string; organisation: string }) {
  return (
    <header data-print-keep className="flex items-start justify-between gap-4 border-b-2 border-gray-900 pb-4 mb-4">
      <div>
        <div className="text-xl font-semibold">{heading}</div>
        <div className="text-gray-600">{dated}</div>
      </div>
      <div className="text-right font-semibold">{organisation || '–'}</div>
    </header>
  );
}

/** The lines: №, item (a part «for» its product; a product linked on screen), SKU,
 *  configuration, unit, quantity — and the total. On paper the header repeats on every page
 *  and a row never splits. */
export function DocumentLinesTable({
  lines,
  units,
  totalTestId,
}: {
  lines: DispatchNoteLine[];
  units: number;
  totalTestId: string;
}) {
  const { t } = useTranslation();
  const headers: [string, string][] = [
    ['no', 'text-left'],
    ['item', 'text-left'],
    ['sku', 'text-left'],
    ['configuration', 'text-left'],
    ['unit', 'text-left'],
    ['quantity', 'text-right'],
  ];
  return (
    <table className="w-full border-collapse">
      <thead>
        <tr>
          {headers.map(([key, align]) => (
            <th key={key} className={`${CELL} bg-gray-100 font-semibold ${align}`}>
              {t(`stock.dispatchNote.${key}`)}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {lines.map((line) => (
          <tr key={line.position}>
            <td className={CELL}>{line.position}</td>
            <td className={CELL}>
              {line.part_name ? (
                t('stock.notes.partOf', { part: line.part_name, product: line.product_name })
              ) : line.product_id != null ? (
                // A way to the product on screen (spec rule 3); on paper it is just the name.
                <SectionLink to={`/products/${line.product_id}`} className="hover:underline print:no-underline">
                  {line.product_name}
                </SectionLink>
              ) : (
                line.product_name
              )}
            </td>
            <td className={CELL}>{line.sku || '–'}</td>
            <td className={CELL}>{configurationText(line, t) || '–'}</td>
            <td className={CELL}>{t('stock.dispatchNote.pcs')}</td>
            <td className={`${CELL} text-right tabular-nums`}>{line.quantity}</td>
          </tr>
        ))}
      </tbody>
      <tfoot>
        <tr className="font-semibold">
          <td colSpan={5} className={CELL}>
            {t('stock.dispatchNote.totalItems', { count: lines.length })}
          </td>
          <td data-testid={totalTestId} className={`${CELL} text-right tabular-nums`}>
            {units}
          </td>
        </tr>
      </tfoot>
    </table>
  );
}

/** The signature lines: a label, the name the snapshot holds (if any) and a line to sign on. */
export function DocumentSignatures({ rows }: { rows: { label: string; who: string }[] }) {
  return (
    <div data-print-keep className="grid grid-cols-2 gap-8 mt-10">
      {rows.map(({ label, who }) => (
        <div key={label} className="flex items-end gap-2">
          <span>{label}</span>
          {who && <span className="font-medium">{who}</span>}
          <span className="h-5 flex-1 border-b border-gray-900" />
        </div>
      ))}
    </div>
  );
}
