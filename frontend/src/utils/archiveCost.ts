import type { Archive } from '../api/client';
import type { ArchiveEnergyFields } from './archiveEnergy';
import type { ArchiveWearBreakdownFields, ArchiveWearFields } from './archiveWear';

/** What the print's total cost chip reads: the server's sum and mark, and what says there is something to open. */
export type ArchiveCostFields = Pick<Archive, 'id' | 'cost'> &
  Partial<Pick<Archive, 'cost_is_estimate' | 'cost_is_full_print' | 'total_cost' | 'total_cost_is_estimate' | 'wear_rows_count'>> &
  ArchiveEnergyFields &
  ArchiveWearFields;

/** What the cost breakdown reads: the chip's fields plus the wear's own rows (the archive's own record). */
export type ArchiveCostBreakdownFields = ArchiveCostFields & ArchiveWearBreakdownFields;

/**
 * Whether a print has a cost to show (spec archive-total-cost): a total, or a part that is there
 * without money – an energy the server could not trust, wear rows charged nothing. Nothing else is
 * worth a chip.
 */
export function hasCostFact(archive: ArchiveCostFields): boolean {
  return archive.total_cost != null || archive.energy_status === 'unavailable' || (archive.wear_rows_count ?? 0) > 0;
}
