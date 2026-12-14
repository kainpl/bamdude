// @vitest-environment node
/**
 * Tests for the nozzle filtering and type comparison of the filament mapping.
 *
 * Regression test for #624: multi-printer filament mapping showed filaments
 * from both nozzles on dual-nozzle printers (H2D). The single-printer path
 * (FilamentMapping.tsx) was fixed in commit 29e9593 but the multi-printer
 * path (InlineMappingEditor in PrinterSelector.tsx) was missed.
 */

import { describe, it, expect } from 'vitest';
import {
  canonicalFilamentType,
  filamentTypesCompatible,
  filterFilamentsByNozzle,
} from '../../utils/amsHelpers';
import type { LoadedFilament } from '../../hooks/useFilamentMapping';

// -- helpers -----------------------------------------------------------------

function makeFilament(overrides: Partial<LoadedFilament> & { globalTrayId: number }): LoadedFilament {
  return {
    type: 'PLA',
    color: '#FFFFFF',
    colorName: 'White',
    amsId: 0,
    trayId: 0,
    isHt: false,
    isExternal: false,
    label: 'AMS1-T1',
    trayInfoIdx: '',
    extruderId: undefined,
    ...overrides,
  };
}

// Dual-nozzle H2D-like setup:
// Left nozzle (extruderId=1): AMS0 with PLA Black (tray 0) and PETG White (tray 1)
// Right nozzle (extruderId=0): AMS1 with PLA White (tray 4) and PLA Red (tray 5)
const H2D_FILAMENTS: LoadedFilament[] = [
  makeFilament({ globalTrayId: 0, type: 'PLA', color: '#000000', colorName: 'Black', amsId: 0, trayId: 0, label: 'AMS1-T1', extruderId: 1 }),
  makeFilament({ globalTrayId: 1, type: 'PETG', color: '#FFFFFF', colorName: 'White', amsId: 0, trayId: 1, label: 'AMS1-T2', extruderId: 1 }),
  makeFilament({ globalTrayId: 4, type: 'PLA', color: '#FFFFFF', colorName: 'White', amsId: 1, trayId: 0, label: 'AMS2-T1', extruderId: 0 }),
  makeFilament({ globalTrayId: 5, type: 'PLA', color: '#FF0000', colorName: 'Red', amsId: 1, trayId: 1, label: 'AMS2-T2', extruderId: 0 }),
];

// -- canonicalFilamentType / filamentTypesCompatible -------------------------

describe('canonicalFilamentType', () => {
  it('maps PA-CF variants to the same canonical type', () => {
    const canonical = canonicalFilamentType('PA-CF');
    expect(canonicalFilamentType('PA12-CF')).toBe(canonical);
    expect(canonicalFilamentType('PAHT-CF')).toBe(canonical);
  });

  it('is case-insensitive', () => {
    expect(canonicalFilamentType('pa-cf')).toBe(canonicalFilamentType('PA-CF'));
    expect(canonicalFilamentType('Pa12-Cf')).toBe(canonicalFilamentType('PA12-CF'));
  });

  it('returns the type unchanged for non-equivalent types', () => {
    expect(canonicalFilamentType('PLA')).toBe('PLA');
    expect(canonicalFilamentType('PETG')).toBe('PETG');
    expect(canonicalFilamentType('ABS')).toBe('ABS');
  });

  it('returns empty string for undefined/empty input', () => {
    expect(canonicalFilamentType(undefined)).toBe('');
    expect(canonicalFilamentType('')).toBe('');
  });
});

describe('filamentTypesCompatible', () => {
  it('treats PA-CF and PA12-CF as compatible', () => {
    expect(filamentTypesCompatible('PA-CF', 'PA12-CF')).toBe(true);
  });

  it('treats PA-CF and PAHT-CF as compatible', () => {
    expect(filamentTypesCompatible('PA-CF', 'PAHT-CF')).toBe(true);
  });

  it('treats PLA and PETG as incompatible', () => {
    expect(filamentTypesCompatible('PLA', 'PETG')).toBe(false);
  });

  it('treats same types as compatible', () => {
    expect(filamentTypesCompatible('PLA', 'PLA')).toBe(true);
  });
});

// -- filterFilamentsByNozzle -------------------------------------------------

describe('filterFilamentsByNozzle', () => {
  it('returns all filaments when nozzle_id is null', () => {
    const result = filterFilamentsByNozzle(H2D_FILAMENTS, null);
    expect(result).toHaveLength(4);
  });

  it('returns all filaments when nozzle_id is undefined', () => {
    const result = filterFilamentsByNozzle(H2D_FILAMENTS, undefined);
    expect(result).toHaveLength(4);
  });

  it('filters to left nozzle (extruderId=1)', () => {
    const result = filterFilamentsByNozzle(H2D_FILAMENTS, 1);
    expect(result).toHaveLength(2);
    expect(result.every((f) => f.extruderId === 1)).toBe(true);
  });

  it('filters to right nozzle (extruderId=0)', () => {
    const result = filterFilamentsByNozzle(H2D_FILAMENTS, 0);
    expect(result).toHaveLength(2);
    expect(result.every((f) => f.extruderId === 0)).toBe(true);
  });
});
