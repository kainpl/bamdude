/**
 * C28 (upstream #3917): the print dialog's provisional mapping takes the nearest colour among
 * the trays without a match, after every slot's good match – the order the server's routing
 * (`filament_routing`, test_nearest_colour_routing_3917.py) reaches. A fallback used to take
 * the first tray of the type, which could be the tray a later slot matched exactly.
 */

import { describe, expect, it } from 'vitest';
import { buildAmsMapping, buildFilamentComparison, type LoadedFilament } from '../../hooks/useFilamentMapping';

const tray = (id: number, color: string, remain?: number): LoadedFilament => ({
  globalTrayId: id, trayId: id, amsId: 0, type: 'PLA', color, colorName: '', label: String(id),
  trayInfoIdx: '', isHt: false, isExternal: false, remain,
});

const req = (slot: number, color: string, extra: Record<string, unknown> = {}) =>
  ({ slot_id: slot, type: 'PLA', color, used_grams: 1, ...extra });

// Black, White, Cyan, Red, Magenta, Yellow.
const CMYK = ['#000000', '#FFFFFF', '#0086D6', '#C12E1F', '#EC008C', '#F4EE2A'].map((c, i) => tray(i, c));

const mapping = (filaments: ReturnType<typeof req>[], trays: LoadedFilament[], preferLowest = false) =>
  buildAmsMapping(buildFilamentComparison({ filaments }, trays, {}, false, undefined, preferLowest));

describe('nearest colour after every good match (#3917)', () => {
  it('maps Bambu palette colours onto a CMYK kit', () => {
    expect(mapping([req(1, '#E24585'), req(2, '#FCE300'), req(3, '#000000')], CMYK)).toEqual([4, 5, 0]);
  });

  it('never lets a fallback take the tray a later slot matches exactly', () => {
    const result = mapping([req(1, '#333333'), req(2, '#000000')], CMYK)!;
    expect(result[1]).toBe(0);
    expect(result[0]).not.toBe(0);
  });

  it('a type-only fallback takes the nearest colour, not the first tray', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#0000FF'), tray(1, '#00FF00'), tray(2, '#C12E1F')])).toEqual([2]);
  });

  it('keeps «lowest remaining first» above the colour', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#C12E1F', 80), tray(1, '#0000FF', 20)], true)).toEqual([1]);
  });

  it('lets the colour decide between equal remaining', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#0000FF', 50), tray(1, '#C12E1F', 50)], true)).toEqual([1]);
  });

  it('leaves a strict-colour slot without a tray rather than falling back', () => {
    expect(mapping([req(1, '#FF0000', { strict_color_match: true })], [tray(0, '#0000FF')])).toEqual([-1]);
  });

  // G03 R6-L1: a similar colour (within the match tolerance) is no rank above «lowest
  // remaining first» – the server's own figures (test_nearest_colour_routing_3917.py).
  it('drains the emptiest spool before a merely similar colour', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#FE0101', 80), tray(1, '#0000FF', 20)], true)).toEqual([1]);
  });

  it('without the preference a similar colour is the nearest and wins', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#FE0101', 80), tray(1, '#0000FF', 20)])).toEqual([0]);
  });

  it('an exact colour stays above the emptiest spool', () => {
    expect(mapping([req(1, '#FF0000')], [tray(0, '#FF0000', 80), tray(1, '#0000FF', 20)], true)).toEqual([0]);
  });

  it('a strict-colour slot takes no merely similar colour', () => {
    const strict = req(1, '#FF0000', { strict_color_match: true });
    expect(mapping([strict], [tray(0, '#EE0505', 80), tray(1, '#0000FF', 20)], true)).toEqual([-1]);
  });

  // G02 C21 (#3763): a shade no eye tells apart (CIEDE2000 below 1) is the same colour.
  it('a strict-colour slot takes a shade no eye tells apart', () => {
    const strict = req(1, '#FF0000', { strict_color_match: true });
    expect(mapping([strict], [tray(0, '#FE0101', 80), tray(1, '#0000FF', 20)], true)).toEqual([0]);
  });
});

describe('the policy comparison ranks as the server does', () => {
  // `ignore_profile` takes the complete-assignment path (`buildPolicyComparison`).
  const policy = (color: string) => req(1, color, { ignore_profile: true });

  it('equal remaining is a tie the nearest colour breaks, not the tray position', () => {
    expect(mapping([policy('#FF0000')], [tray(0, '#0000FF', 50), tray(1, '#C12E1F', 50)], true)).toEqual([1]);
  });

  it('lower remaining still wins over a nearer colour', () => {
    expect(mapping([policy('#FF0000')], [tray(0, '#C12E1F', 80), tray(1, '#0000FF', 20)], true)).toEqual([1]);
  });

  it('without the preference the nearest colour wins', () => {
    expect(mapping([policy('#FF0000')], [tray(0, '#0000FF', 20), tray(1, '#C12E1F', 80)])).toEqual([1]);
  });
});
