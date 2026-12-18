import { Wrench } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { wearParts, type ArchiveWearFields } from '../utils/archiveWear';
import { formatMoney } from '../utils/currency';


/**
 * The wear charged to one print, as the server stamped it when the print ended — beside the
 * energy cost. The hint names the printer's counter hours it was charged for and what the figure
 * is made of: depreciation, the rate without depreciation that was applied, or both (a print that
 * crossed the end of the printer's life). A print stamped before the counter was kept keeps its
 * old hint. `currency` is a code or an already resolved symbol; the formatter takes either.
 */
export function ArchiveWearFact({
  archive,
  currency,
  className,
  iconClassName,
}: {
  archive: ArchiveWearFields;
  currency: string;
  className: string;
  iconClassName: string;
}) {
  const { t } = useTranslation();
  if (archive.wear_cost == null) return null;
  const parts = wearParts(archive);
  let title: string;
  if (parts == null) {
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
  return (
    <span className={className} data-hint={title}>
      <Wrench className={iconClassName} />
      {formatMoney(archive.wear_cost, currency)}
    </span>
  );
}
