// @vitest-environment node
/**
 * A direct rack's K-profile row names the PrintTool that measured it (N01 C).
 *
 * Bambu Studio files a rack's K with `nozzle_pos` 0x10 + dock and `nozzle_sn`; a
 * toolhead's own nozzle is 0 / 1, an unknown one -1. The PrintTool is provenance —
 * Studio selects by filament, diameter and flow — so the badge and the filter read it,
 * and a delete carries the pair back exactly as the row holds it.
 */
import { describe, it, expect } from 'vitest';
import { nozzleIdLabel, rackHotendOf, rackPrintTool, slotKOptionPrefix } from '../../utils/kprofileHotend';

describe('slotKOptionPrefix', () => {
  it('prefixes a rack slot\'s K option as Studio does: R / L, the PrintTool, else N/A', () => {
    expect(slotKOptionPrefix({ nozzle_pos: 0 })).toBe('R');
    expect(slotKOptionPrefix({ nozzle_pos: 1 })).toBe('L');
    expect(slotKOptionPrefix({ nozzle_pos: 0x13 })).toBe('4');
    expect(slotKOptionPrefix({ nozzle_pos: -1 })).toBe('N/A');
  });
});

describe('nozzleIdLabel', () => {
  it('writes Studio\'s Nozzle ID cell: R for the toolhead code 0, the PrintTool for a dock, else N/A', () => {
    expect(nozzleIdLabel({ nozzle_pos: 0 })).toBe('R');
    expect(nozzleIdLabel({ nozzle_pos: 0x10 })).toBe('1');
    expect(nozzleIdLabel({ nozzle_pos: 0x15 })).toBe('6');
    expect(nozzleIdLabel({ nozzle_pos: 1 })).toBe('N/A');
    expect(nozzleIdLabel({ nozzle_pos: -1 })).toBe('N/A');
    expect(nozzleIdLabel({})).toBe('N/A');
  });
});

describe('rackPrintTool', () => {
  it('reads a rack dock as PrintTool dock + 1', () => {
    expect(rackPrintTool({ nozzle_pos: 0x10 })).toBe(1);
    expect(rackPrintTool({ nozzle_pos: 0x15 })).toBe(6);
  });

  it('names no PrintTool for a toolhead nozzle, an unknown one or a row without the field', () => {
    expect(rackPrintTool({ nozzle_pos: 0 })).toBeNull();
    expect(rackPrintTool({ nozzle_pos: 1 })).toBeNull();
    expect(rackPrintTool({ nozzle_pos: -1 })).toBeNull();
    expect(rackPrintTool({})).toBeNull();
  });
});

describe('rackHotendOf', () => {
  it('sends the row\'s hotend back on a delete when the row names one', () => {
    expect(rackHotendOf({ nozzle_pos: 0x12, nozzle_sn: 'SN-3' })).toEqual({ nozzle_pos: 0x12, nozzle_sn: 'SN-3' });
    expect(rackHotendOf({ nozzle_pos: 0 })).toEqual({ nozzle_pos: 0, nozzle_sn: '' });
  });

  it('adds nothing for a row of a printer that reports no hotend position', () => {
    expect(rackHotendOf({ nozzle_pos: -1, nozzle_sn: '' })).toEqual({});
    expect(rackHotendOf({})).toEqual({});
  });
});
