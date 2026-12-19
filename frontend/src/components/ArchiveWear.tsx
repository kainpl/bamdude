import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Wrench } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import { wearParts, type ArchiveWearBreakdownFields, type ArchiveWearFields } from '../utils/archiveWear';
import { formatMoney } from '../utils/currency';
import { Modal } from './Modal';


/**
 * The wear charged to one print, as the server stamped it when the print ended — beside the
 * energy cost. The figure is the print's total: the printer's part and its accessories' and
 * parts' rows. The hint names the printer's counter hours its part was charged for and what that
 * part is made of: depreciation, the rate without depreciation that was applied, or both (a print
 * that crossed the end of the printer's life). A print stamped before the counter was kept keeps
 * its old hint. With the archive's id the chip opens what the print wore — also for a print that
 * wore accessories and parts but was charged nothing (rows of units alone), shown as «–».
 * `currency` is a code or an already resolved symbol; the formatter takes either.
 */
export function ArchiveWearFact({
  archive,
  archiveId,
  currency,
  className,
  iconClassName,
}: {
  archive: ArchiveWearFields;
  archiveId?: number;
  currency: string;
  className: string;
  iconClassName: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const rowsOnly = archive.wear_cost == null && (archive.wear_rows_count ?? 0) > 0 && archiveId != null;
  if (archive.wear_cost == null && !rowsOnly) return null;
  const parts = wearParts(archive);
  let title: string;
  if (rowsOnly) {
    title = t('archives.wear.nothingCharged');
  } else if (parts == null) {
    title =
      archive.wear_rate != null
        ? t('archives.wear.titleWithRate', { rate: formatMoney(archive.wear_rate, currency) })
        : t('archives.wear.title');
  } else {
    const lines: string[] = [];
    if (parts.depreciation) {
      lines.push(
        t('archives.wear.depreciationPart', {
          amount: formatMoney(parts.depreciation.amount, currency),
          hours: parts.depreciation.hours.toFixed(2),
          rate: formatMoney(parts.depreciation.amount / parts.depreciation.hours, currency),
        }),
      );
    }
    if (parts.flat) {
      lines.push(
        t('archives.wear.flatPart', {
          hours: parts.flat.hours.toFixed(2),
          rate: formatMoney(parts.flat.rate, currency),
        }),
      );
    }
    title = `${t('archives.wear.titleHours', { hours: parts.hours.toFixed(2) })}: ${lines.join(', ')}`;
  }
  if (archiveId == null) {
    return (
      <span className={className} data-hint={title}>
        <Wrench className={iconClassName} />
        {archive.wear_cost == null ? t('archives.wear.noFigure') : formatMoney(archive.wear_cost, currency)}
      </span>
    );
  }
  return (
    <>
      <button
        type="button"
        className={`${className} hover:text-white`}
        data-hint={`${title} · ${t('archives.wear.open')}`}
        onClick={(event) => {
          // The chip sits in a row that opens its own things on a click.
          event.stopPropagation();
          setOpen(true);
        }}
      >
        <Wrench className={iconClassName} />
        {archive.wear_cost == null ? t('archives.wear.noFigure') : formatMoney(archive.wear_cost, currency)}
      </button>
      {open && <ArchiveWearModal archiveId={archiveId} currency={currency} onClose={() => setOpen(false)} />}
    </>
  );
}

/** The archive's own record carries its rows: the lists do not. */
function ArchiveWearModal({ archiveId, currency, onClose }: { archiveId: number; currency: string; onClose: () => void }) {
  const { t } = useTranslation();
  const { data } = useQuery({ queryKey: ['archive-detail', archiveId], queryFn: () => api.getArchive(archiveId) });
  return (
    <Modal title={t('archives.wear.breakdownTitle')} icon={<Wrench className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="lg">
      {data ? (
        <ArchiveWearBreakdown archive={data} currency={currency} />
      ) : (
        <p className="text-sm text-bambu-gray">{t('archives.wear.loading')}</p>
      )}
    </Modal>
  );
}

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
