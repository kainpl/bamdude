/**
 * A print's wear says what it is made of (spec printer-depreciation): the printer's own counter
 * hours, charged as depreciation, at the rate without depreciation, or both. A print stamped
 * before the counter was kept (no `wear_hours`) keeps the words it always had. The words stand
 * beside the wear figure in the print's cost breakdown (spec archive-total-cost).
 */
import { describe, expect, it } from 'vitest';

import i18n from '../../i18n';
import { wearHint } from '../../utils/archiveWear';
import type { ArchiveWearFields } from '../../utils/archiveWear';

const fact = (fields: Partial<ArchiveWearFields>): ArchiveWearFields => ({
  wear_cost: null,
  wear_rate: null,
  wear_hours: null,
  wear_depreciation: null,
  wear_depreciation_hours: null,
  ...fields,
});

const hintOf = (archive: ArchiveWearFields) => wearHint(archive, '$', i18n.t);

describe('wearHint', () => {
  it('names a print charged by depreciation alone', () => {
    const hint = hintOf(fact({ wear_cost: 2, wear_hours: 2, wear_depreciation: 2, wear_depreciation_hours: 2 }));

    expect(hint).toMatch(/2\.00 h/);
    expect(hint).toMatch(/depreciation \$2\.00/i);
    // The depreciation rate applied is named too: the figure over its hours.
    expect(hint).toMatch(/\$1\.00 per hour/i);
    expect(hint).not.toMatch(/without depreciation/i);
  });

  it('names no depreciation part of zero hours', () => {
    const hint = hintOf(
      fact({ wear_cost: 2, wear_rate: 2, wear_hours: 1, wear_depreciation: 0, wear_depreciation_hours: 0 }),
    );

    expect(hint).not.toMatch(/depreciation \$0\.00/i);
    expect(hint).toMatch(/1\.00 h without depreciation at \$2\.00/i);
  });

  it('names both parts of a print that crossed the end of the printer’s life', () => {
    const hint = hintOf(
      fact({ wear_cost: 2.5, wear_rate: 0.5, wear_hours: 3, wear_depreciation: 2, wear_depreciation_hours: 2 }),
    );

    expect(hint).toMatch(/3\.00 h/);
    expect(hint).toMatch(/depreciation \$2\.00 for 2\.00 h/i);
    expect(hint).toMatch(/1\.00 h without depreciation at \$0\.50/i);
  });

  it('names a print at the rate without depreciation', () => {
    const hint = hintOf(fact({ wear_cost: 1.5, wear_rate: 0.5, wear_hours: 3 }));

    expect(hint).toMatch(/3\.00 h/);
    expect(hint).toMatch(/without depreciation at \$0\.50/i);
    expect(hint).not.toMatch(/depreciation \$/i);
  });

  it('keeps the old words for a print stamped before the counter was kept', () => {
    expect(hintOf(fact({ wear_cost: 1.25, wear_rate: 2 }))).toBe(
      'Printer wear charged to this print, at $2.00 per printing hour',
    );
  });

  it('says nothing was charged for a print with no wear figure', () => {
    expect(hintOf(fact({}))).toBe('Nothing was charged for wear');
  });
});
