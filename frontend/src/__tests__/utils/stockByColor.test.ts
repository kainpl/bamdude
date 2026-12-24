/** What is left of each colour (upstream #3284): the rows the By color panel adds up. */
import { describe, it, expect } from 'vitest';
import { stockByColor, type ColorStockRow } from '../../utils/inventoryGrouping';

const row = (over: Partial<ColorStockRow>): ColorStockRow => ({
  material: 'PLA', subtype: 'Basic', brand: 'Bambu Lab', color_name: 'Black', rgba: '000000FF',
  extra_colors: null, effect_type: null, count: 1, remaining_g: 1000, ...over,
});
const stored = (r: ColorStockRow) => r.color_name;

describe('stockByColor', () => {
  it('adds up one material, subtype and colour name across brands and shades', () => {
    const rows = stockByColor([
      row({ remaining_g: 1200, count: 2 }),
      row({ brand: 'Polymaker', color_name: ' black ', rgba: '101010FF', remaining_g: 1500 }),
      row({ subtype: 'Matte', remaining_g: 900 }),
    ], stored);
    expect(rows.map((r) => [r.material, r.subtype, r.colorName, r.spools, r.remaining])).toEqual([
      ['PLA', 'Basic', 'Black', 3, 2700],
      ['PLA', 'Matte', 'Black', 1, 900],
    ]);
    expect(rows[0].brands).toEqual(['Bambu Lab', 'Polymaker']);
    // The swatch is the biggest share's.
    expect(rows[0].sample.rgba).toBe('101010FF');
  });

  it('keeps two unnamed colours apart by their hex', () => {
    const rows = stockByColor([row({ color_name: null, rgba: 'aa0000ff' }), row({ color_name: null, rgba: '00AA00FF' })], () => null);
    expect(rows.map((r) => r.colorName).sort()).toEqual(['#00AA00', '#AA0000']);
  });

  it('keeps two unnamed multicolor spools apart by all their colors', () => {
    // Spoolman sends grey for a spool that has only its color stops.
    const silk = { subtype: 'Silk', color_name: null, rgba: '808080FF' };
    const rows = stockByColor([
      row({ ...silk, extra_colors: 'ff0000,0000ff', remaining_g: 500 }),
      row({ ...silk, extra_colors: 'FFD700,C0C0C0', remaining_g: 200 }),
    ], () => null);
    expect(rows.map((r) => [r.colorName, r.remaining])).toEqual([['#FF0000 + #0000FF', 500], ['#FFD700 + #C0C0C0', 200]]);
  });

  it('puts the material with the most left first, whatever its case, then the heaviest colour', () => {
    const rows = stockByColor([
      row({ material: 'PETG', color_name: 'Blue', remaining_g: 1600 }),
      row({ material: 'PLA', color_name: 'White', remaining_g: 900 }),
      row({ material: 'pla', color_name: 'Black', remaining_g: 1000 }),
    ], stored);
    expect(rows.map((r) => r.colorName)).toEqual(['Black', 'White', 'Blue']);
  });
});
