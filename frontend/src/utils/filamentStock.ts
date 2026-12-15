import type { AutoQueueFilamentOverride, FilamentStockEntry } from '../api/client';
import { canonicalFilamentType, forcedColorsMatch, normalizeColorForCompare } from './amsHelpers';

/**
 * The inventory's stock as AutoQueue's filament override reads it (G02 N16, upstream #3590): which
 * entries a channel's type + colour + variant names, and what they hold. The backend's
 * `inventory_stock.stock_in` is the same rule for the waiting reason.
 */

export const hex6 = (color: string) => normalizeColorForCompare(color).toUpperCase();

/** A channel's variant (`tray_info_idx`) matches an entry's when either side names none. */
export const variantMatches = (a: string | null | undefined, b: string | null | undefined) => !a || !b || a === b;

/** The inventory entries a type + colour + variant names, as the backend's `stock_in` reads them
 * (a colour no eye tells apart counts, `forcedColorsMatch`, #3763). */
export function stockMatching(entries: FilamentStockEntry[], type: string, color: string, idx: string | null | undefined) {
  const canonical = canonicalFilamentType(type);
  return entries.filter(entry => canonicalFilamentType(entry.type) === canonical
    && forcedColorsMatch(entry.color, color) && variantMatches(idx, entry.tray_info_idx));
}

/** Spools, grams and unknown weights of the entries; `null` when the inventory never knew the filament. */
export function stockTotals(entries: FilamentStockEntry[]) {
  if (entries.length === 0) return null;
  return entries.reduce((sum, entry) => ({
    count: sum.count + entry.spool_count,
    grams: sum.grams + entry.remaining_grams,
    unknown: sum.unknown + (entry.unknown_weight_spools ?? 0),
  }), { count: 0, grams: 0, unknown: 0 });
}

/** The shortage a pinned channel meets in the inventory, or `null`: none left, or less than the job needs. */
export function stockShortage(override: AutoQueueFilamentOverride | undefined, fileType: string,
  stock: FilamentStockEntry[] | null, neededGrams: number): { kind: 'none' } | { kind: 'short'; remaining: number } | null {
  if (!stock || !override?.force_color_match || !override.color) return null;
  const totals = stockTotals(stockMatching(stock, override.type || fileType, override.color, override.tray_info_idx));
  if (!totals) return null;
  if (totals.count === 0) return { kind: 'none' };
  // An unknown weight makes the grams a lower bound: no shortage can be claimed from them.
  if (totals.unknown === 0 && neededGrams > totals.grams) return { kind: 'short', remaining: totals.grams };
  return null;
}
