import type { Archive } from '../api/client';

export type ArchiveWearFields = Pick<
  Archive,
  'wear_cost' | 'wear_rate' | 'wear_hours' | 'wear_depreciation' | 'wear_depreciation_hours'
> &
  Partial<Pick<Archive, 'wear_rows_count'>>;

/** What the breakdown of a print's wear reads: its total, the printer's part and the rows. */
export type ArchiveWearBreakdownFields = Pick<Archive, 'wear_cost' | 'wear_printer_cost' | 'wear_rows'>;

/** Whether the server stamped a wear figure on this print. No figure is null, never a zero. */
export function hasWearFact(archive: ArchiveWearFields): boolean {
  return archive.wear_cost != null;
}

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
