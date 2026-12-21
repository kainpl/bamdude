import type { TFunction } from 'i18next';
import type { Archive } from '../api/client';
import { formatMoney } from './currency';

export type ArchiveWearFields = Pick<
  Archive,
  'wear_cost' | 'wear_rate' | 'wear_hours' | 'wear_depreciation' | 'wear_depreciation_hours'
> &
  Partial<Pick<Archive, 'wear_rows_count'>>;

/** What the breakdown of a print's wear reads: its total, the printer's part and the rows. */
export type ArchiveWearBreakdownFields = Pick<Archive, 'wear_cost' | 'wear_printer_cost' | 'wear_rows'>;

/**
 * What a print's wear is made of: its counter hours, the depreciation part (with its hours) and
 * the hours at the rate without depreciation. Null for a print stamped before the counter was
 * kept (no `wear_hours`): its figure is the measured time at `wear_rate`, as it always was.
 */
export function wearParts(archive: ArchiveWearFields): {
  hours: number;
  depreciation: { amount: number; hours: number } | null;
  flat: { hours: number; rate: number } | null;
} | null {
  if (archive.wear_cost == null || archive.wear_hours == null) return null;
  const hours = archive.wear_hours;
  const depreciationHours = archive.wear_depreciation_hours ?? hours;
  // A part of no hours is no part: its basis is the rate without depreciation alone.
  const depreciation =
    archive.wear_depreciation != null && depreciationHours > 0.005
      ? { amount: archive.wear_depreciation, hours: depreciationHours }
      : null;
  const flatHours = Math.max(0, hours - (depreciation?.hours ?? 0));
  const flat = archive.wear_rate != null && flatHours > 0.005 ? { hours: flatHours, rate: archive.wear_rate } : null;
  return { hours, depreciation, flat };
}

/**
 * What a print's wear figure is made of, in words, as the server stamped it when the print ended:
 * the printer's counter hours its part was charged for and whether that part is depreciation, the
 * rate without depreciation, or both (a print that crossed the end of the printer's life). A print
 * stamped before the counter was kept keeps its old words; a print that wore accessories and parts
 * but was charged nothing says so. `currency` is a code or an already resolved symbol.
 */
export function wearHint(archive: ArchiveWearFields, currency: string, t: TFunction): string {
  if (archive.wear_cost == null) return t('archives.wear.nothingCharged');
  const parts = wearParts(archive);
  if (parts == null) {
    return archive.wear_rate != null
      ? t('archives.wear.titleWithRate', { rate: formatMoney(archive.wear_rate, currency) })
      : t('archives.wear.title');
  }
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
  return `${t('archives.wear.titleHours', { hours: parts.hours.toFixed(2) })}: ${lines.join(', ')}`;
}
