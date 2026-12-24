/**
 * The spool form's Brand list. A person names their own presets after the
 * printer as well ("A1 Mini Sunlu PETG"), so the brand of such a preset is the
 * vendor it carries, never the words before its material; a brand spelt two
 * ways ("Sunlu", "SUNLU") is one entry.
 */

import { describe, it, expect } from 'vitest';
import { extractBrandsFromPresets, listedBrand, mergeBrands, presetBrand } from '../../../components/spool-form/utils';
import type { LocalPreset, SlicerSetting } from '../../../api/client';

const cloud = (name: string, is_custom: boolean, filament_vendor?: string | null): SlicerSetting => ({
  setting_id: name, name, type: 'filament', version: null, user_id: null, updated_time: null, is_custom, filament_vendor,
});
const local = (name: string, filament_vendor: string | null) => ({ id: 1, name, preset_type: 'filament', filament_vendor }) as LocalPreset;

describe('presetBrand', () => {
  it.each([
    ['the vendor of a preset of their own', cloud('A1 Mini Sunlu PETG', true, 'Sunlu'), 'Sunlu'],
    ['none when their preset carries no vendor', cloud('A1 Mini Sunlu PETG (0.6mm)', true, null), ''],
    ['none from a server that does not send it yet', cloud('P1S Sunlu PETG (0.4mm)', true), ''],
    ['the start of a stock preset\'s name', cloud('Bambu PLA Basic @BBL X1C', false, 'Bambu Lab'), 'Bambu'],
    ['the vendor of a local preset', local('X2D Sunlu PETG', ' Sunlu '), 'Sunlu'],
    ['none for a local preset without one', local('X2D Sunlu PETG', null), ''],
  ])('is %s', (_what, preset, brand) => {
    expect(presetBrand(preset)).toBe(brand);
  });
});

describe('the brand list', () => {
  it('names no printer and spells a brand as the colour catalogue does', () => {
    const presets = extractBrandsFromPresets(
      [cloud('A1 Mini Sunlu PETG', true, 'Sunlu'), cloud('A1mini Sunlu PETG (0.6mm)', true, 'Generic')],
      [local('P1S Acme PETG', 'ACME')],
    );
    const brands = mergeBrands(['Sunlu', 'Acme'], presets);

    expect(brands.filter((brand) => /sunlu|acme|generic/i.test(brand))).toEqual(['Acme', 'Generic', 'Sunlu']);
  });

  it('gives a brand the spelling it is listed under, and keeps one it does not list', () => {
    expect(listedBrand('SUNLU', ['Sunlu'])).toBe('Sunlu');
    expect(listedBrand('Kingroon', ['Sunlu'])).toBe('Kingroon');
  });
});
