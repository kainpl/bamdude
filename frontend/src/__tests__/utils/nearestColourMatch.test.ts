// @vitest-environment node
/**
 * The print dialog must pick the same spool the scheduler would.
 *
 * Ported from upstream #2804 / #2823 with its #2804 follow-up folded in. Two
 * halves, and both matter for the same reason: until the server's preview
 * answers, **what this dialog shows is what a person pins** by setting a slot
 * by hand, and the backend will not re-derive a pinned mapping. Once it has
 * answered, the panel shows the server's plan and a hand-set slot keeps it for
 * the other slots (G03 R6-M1). A badge that disagrees with the scheduler is not
 * a cosmetic bug — it is a promise about which spool will be used.
 *
 * ⚠️ The server has the twin again: the routing ranks the trays without an
 * exact colour match by `utils/color_utils.perceptual_color_distance` (C28,
 * #3917), and `test_perceptual_color_distance.py` holds it to the figures
 * below. Change one side, change both.
 */

import { readFileSync } from 'node:fs';
import { describe, it, expect } from 'vitest';

import {
  COLOR_QUALITY_MAX,
  colorDistance,
  colorQuality,
  filamentTypesCompatible,
} from '../../utils/amsHelpers';

describe('colorDistance', () => {
  // Sharma, Wu & Dalal reference pairs, expressed as the sRGB hexes that
  // produce them — so the conversion and the metric are checked end to end
  // rather than the metric alone against L*a*b* triples.
  it('is zero for a colour against itself', () => {
    expect(colorDistance('1E4821', '1E4821')).toBeCloseTo(0, 9);
  });

  it('is symmetric', () => {
    expect(colorDistance('1E4821', '38202F')).toBeCloseTo(colorDistance('38202F', '1E4821')!, 12);
  });

  it('accepts a leading hash', () => {
    expect(colorDistance('#1E4821', '1E4821')).toBeCloseTo(0, 9);
  });

  it('ignores alpha – a transparent filament must still match itself', () => {
    expect(colorDistance('1E4821FF', '1E482100')).toBeCloseTo(0, 9);
  });

  it('returns null rather than a number for something unreadable', () => {
    for (const bad of ['', undefined, '12345', 'ZZZZZZ']) {
      expect(colorDistance(bad, '1E4821')).toBeNull();
      expect(colorDistance('1E4821', bad)).toBeNull();
    }
  });

  it('agrees with the backend to the digit the backend test pins', () => {
    // ⚠️ These are the backend's own measured outputs. If either side changes,
    // this fails — which is the point: the dialog must not promise a spool the
    // scheduler would not pick.
    expect(colorDistance('1E4821', '007040')).toBeCloseTo(13.421021813237324, 6);
    expect(colorDistance('1E4821', '301020')).toBeCloseTo(44.193208251361014, 6);
  });

  it('quantises to the whole number the server ranks by (C28)', () => {
    // `filament_routing.color_quality` – test_nearest_colour_routing_3917.py pins the same 8658.
    expect(colorQuality('1E4821', '007040')).toBe(8658);
    expect(colorQuality('FF0000', 'FF0000')).toBe(COLOR_QUALITY_MAX);
    expect(colorQuality(undefined, 'FF0000')).toBe(0);
    expect(colorQuality('000000', 'FFFFFF')).toBe(0);
  });

  it('disagrees with RGB where RGB is wrong', () => {
    // Same measured pair as the backend test: a required dark green with two
    // candidates at the same RGB distance, one green and one dark purple.
    const green = colorDistance('1E4821', '007040')!;
    const purple = colorDistance('1E4821', '301020')!;
    expect(green).toBeLessThan(purple / 3);
  });
});

describe('type comparison agrees with the scheduler everywhere', () => {
  it('treats the nylon group as one material', () => {
    expect(filamentTypesCompatible('PA-CF', 'PA12-CF')).toBe(true);
    expect(filamentTypesCompatible('PAHT-CF', 'PA-CF')).toBe(true);
  });

  it('does not treat product variants as interchangeable', () => {
    expect(filamentTypesCompatible('PLA Basic', 'PLA')).toBe(false);
  });

  it('leaves no raw type comparison behind in the mapping code', () => {
    // ⚠️ The badge used to compare raw strings while the scheduler grouped the
    // nylons, so it called a pairing the printer accepts a mismatch — and the
    // manual override picker, which groups by canonical type, then offered the
    // very spool the badge had rejected.
    for (const path of [
      'src/hooks/useFilamentMapping.ts',
      'src/hooks/useMultiPrinterFilamentMapping.ts',
      'src/components/PrintModal/PrinterSelector.tsx',
    ]) {
      const source = readFileSync(path, 'utf8');
      expect(source, path).not.toMatch(/\.type\?\.toUpperCase\(\) === \w+\.type\?\.toUpperCase\(\)/);
    }
  });
});
