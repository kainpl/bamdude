// @vitest-environment node
/**
 * "Prefer lowest remaining filament" in the Print dialog's candidate order.
 *
 * Back-audit finding, row D1 of 0.2.4.7->0.2.4.8. The setting was honoured only
 * by AutoQueue; the dialog answered the same question by rules of its own, so
 * the tray it showed could be one the machine would not have chosen.
 *
 * ⚠️ An ordinary add no longer PINS a mapping — it is stored as routed
 * automatically and picks its tray at dispatch — so what this rule governs here
 * is which candidate the dialog RANKS first, and it has to be the one routing
 * would reach for, or the dialog promises a spool the dispatch would not pick.
 *
 * The rule mirrors the backend (`print_scheduler._prefer_lowest_sort_key`,
 * imported by `filament_preflight`): sort the candidate pool ascending by
 * `remain`, unknown (-1) last, and let each match tier pick the first hit. That
 * makes it a tiebreaker WITHIN a tier — it must never promote a worse-matching
 * spool over a better one.
 */

import { describe, it, expect } from 'vitest';
import { remainSortKey, sortByRemainAscending } from '../../utils/amsHelpers';

const f = (globalTrayId: number, type: string, color: string, remain: number, extruderId = 0) => ({
  globalTrayId,
  type,
  color,
  remain,
  extruderId,
});

describe('remainSortKey', () => {
  it('orders by remaining percentage', () => {
    expect(remainSortKey({ remain: 10 })).toBeLessThan(remainSortKey({ remain: 90 }));
  });

  it('pushes unmeasurable spools past the 0-100 range', () => {
    // -1 means no RFID / calibration off. Such a spool is only chosen when
    // nothing measurable qualifies — same 101 sentinel the backend uses.
    expect(remainSortKey({ remain: -1 })).toBe(101);
    expect(remainSortKey({})).toBe(101);
    expect(remainSortKey({ remain: 100 })).toBeLessThan(remainSortKey({ remain: -1 }));
  });
});

describe('sortByRemainAscending', () => {
  it('does not mutate its input', () => {
    const input = [f(1, 'PLA', '#FF0000', 80), f(2, 'PLA', '#FF0000', 20)];
    const sorted = sortByRemainAscending(input);
    expect(input[0].globalTrayId).toBe(1);
    expect(sorted[0].globalTrayId).toBe(2);
  });
});
