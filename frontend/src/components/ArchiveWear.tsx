import { useTranslation } from 'react-i18next';
import type { ArchiveWearBreakdownFields } from '../utils/archiveWear';
import { formatMoney } from '../utils/currency';

/** Units as the server rounds them: up to two decimals, no trailing zeros. */
function units(value: number): string {
  return String(Math.round(value * 100) / 100);
}

/**
 * What a print wore: the printer's part, then each accessory and part in its own basis with its
 * money — «–» where nothing was charged (no valuation), never a zero — and the print's total.
 * Every figure is the server's.
 */
export function ArchiveWearBreakdown({ archive, currency }: { archive: ArchiveWearBreakdownFields; currency: string }) {
  const { t } = useTranslation();
  const money = (value: number | null | undefined) =>
    value == null ? t('archives.wear.noFigure') : formatMoney(value, currency);
  return (
    <table className="w-full text-sm">
      <tbody>
        <tr data-testid="wear-printer" className="border-b border-bambu-dark-tertiary">
          <td className="py-1.5 text-white" colSpan={2}>
            {t('archives.wear.printerPart')}
          </td>
          <td className="py-1.5 text-right tabular-nums text-white">{money(archive.wear_printer_cost)}</td>
        </tr>
        {(archive.wear_rows ?? []).map((row, index) => (
          <tr key={`${row.subject_code}-${index}`} data-testid={`wear-row-${index}`} className="border-b border-bambu-dark-tertiary">
            <td className="py-1.5">
              <span className="text-white">{row.subject_name}</span>
              <span className="ml-2 text-xs text-bambu-gray">
                {[row.subject_code, row.subject_serial].filter(Boolean).join(' · ')}
              </span>
              {row.restored && <span className="ml-2 text-xs text-bambu-gray">{t('archives.wear.restored')}</span>}
            </td>
            <td className="py-1.5 text-right tabular-nums text-bambu-gray">
              {t('archives.wear.units', { units: units(row.units), unit: t(`spareParts.valuation.units.${row.basis}`) })}
            </td>
            <td className="py-1.5 text-right tabular-nums text-white">{money(row.amount)}</td>
          </tr>
        ))}
        <tr data-testid="wear-total">
          <td className="pt-2 text-bambu-gray" colSpan={2}>
            {t('archives.wear.total')}
          </td>
          <td className="pt-2 text-right tabular-nums font-medium text-white">{money(archive.wear_cost)}</td>
        </tr>
      </tbody>
    </table>
  );
}
