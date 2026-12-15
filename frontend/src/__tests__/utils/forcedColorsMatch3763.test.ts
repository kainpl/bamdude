/**
 * G02 C21 (upstream #3763): a forced colour accepts a colour no eye tells apart – the twin
 * of the backend's `forced_colors_match` (test_forced_colour_near_identical_3763.py). The
 * reporter's spool reports 55B688 while the 3MF asks for 55B687.
 */

import { describe, expect, it } from 'vitest';
import type { FilamentStockEntry } from '../../api/client';
import { buildAmsMapping, buildFilamentComparison, type LoadedFilament } from '../../hooks/useFilamentMapping';
import { colorDistance, filamentColorMatches, forcedColorsMatch } from '../../utils/amsHelpers';
import { stockMatching } from '../../utils/filamentStock';

const WANTED = '#55B687';
const SPOOL = '#55B688'; // one unit of blue off: a CIEDE2000 delta-E of about 0.26
const VISIBLE = '#55B68C'; // five units off: about 1.3, an eye can tell it apart

describe('forcedColorsMatch', () => {
  it('puts the two shades below and above a noticeable difference', () => {
    expect(colorDistance(WANTED, SPOOL)!).toBeLessThan(1);
    expect(colorDistance(WANTED, VISIBLE)!).toBeGreaterThan(1);
  });

  it('takes the reported shades as the same colour and not one an eye tells apart', () => {
    expect(forcedColorsMatch(WANTED, SPOOL)).toBe(true);
    expect(forcedColorsMatch('55b687', '55B688FF')).toBe(true);
    expect(forcedColorsMatch(WANTED, VISIBLE)).toBe(false);
  });

  it('still matches the same hex, and a missing colour matches nothing', () => {
    expect(forcedColorsMatch('#FFFFFF', 'ffffffFF')).toBe(true);
    expect(forcedColorsMatch(WANTED, '')).toBe(false);
    expect(forcedColorsMatch(undefined, undefined)).toBe(false);
  });

  it('is what a strict slot asks of the declared colour', () => {
    expect(filamentColorMatches({ color: WANTED, strict_color_match: true }, { color: SPOOL })).toBe(true);
    expect(filamentColorMatches({ color: WANTED, strict_color_match: true }, { color: VISIBLE })).toBe(false);
  });
});

const tray = (id: number, color: string, remain?: number): LoadedFilament => ({
  globalTrayId: id, trayId: id, amsId: 0, type: 'PLA', color, colorName: '', label: String(id),
  trayInfoIdx: '', isHt: false, isExternal: false, remain,
});

const strict = { slot_id: 1, type: 'PLA', color: WANTED, used_grams: 1, strict_color_match: true };

const mapping = (trays: LoadedFilament[], preferLowest = false) =>
  buildAmsMapping(buildFilamentComparison({ filaments: [strict] }, trays, {}, false, undefined, preferLowest));

describe('the print dialog maps a strict slot as the routing does', () => {
  it('maps the spool of the report', () => {
    expect(mapping([tray(0, '#000000'), tray(2, SPOOL)])).toEqual([2]);
  });

  it('leaves a visibly different shade unmapped', () => {
    expect(mapping([tray(0, VISIBLE)])).toEqual([-1]);
  });

  it('puts the very same hex before a shade no eye tells apart', () => {
    expect(mapping([tray(0, SPOOL, 5), tray(1, WANTED, 90)], true)).toEqual([1]);
    expect(mapping([tray(0, SPOOL), tray(1, WANTED)])).toEqual([1]);
  });
});

const entry = (color: string): FilamentStockEntry => ({
  type: 'PLA', color, tray_info_idx: '', subtype: 'Silk', color_name: 'Jadeite', rgba: null,
  extra_colors: null, effect_type: null, spool_count: 1, remaining_grams: 800, unknown_weight_spools: 0,
});

describe('the inventory stock of a forced colour', () => {
  it('counts a spool no eye tells apart and not one an eye can', () => {
    expect(stockMatching([entry('#55B688'), entry('#55B68C')], 'PLA', WANTED, '')).toHaveLength(1);
  });
});
