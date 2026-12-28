/** What is left on the farm, in DrukArmy's words: its materials, its colours, its grams. */

import { describe, expect, it } from 'vitest';

import type { ColorStockRow } from '../../utils/inventoryGrouping';
import { byFarmStock, farmFilament } from '../../components/drukarmy/farmFilament';

const left = (material: string, rgba: string | null, remaining_g: number, more: Partial<ColorStockRow> = {}): ColorStockRow => ({
  material, rgba, remaining_g, subtype: null, brand: null, color_name: null, extra_colors: null, effect_type: null, count: 1, ...more,
});
const MATERIALS = [
  { id: 1, name: 'PLA', count: null },
  { id: 2, name: 'PETG', count: null },
  { id: 3, name: 'ABS/ASA', count: null },
  { id: 4, name: 'PETG Carboon', count: null },
  { id: 5, name: 'TPU 95A', count: null },
];
const colorsOf = (...rows: ColorStockRow[]) => farmFilament(rows, MATERIALS).slice(1).map(({ asks }) => asks.color);

describe('farmFilament', () => {
  it('finds a material under the name DrukArmy gives it', () => {
    const stock = farmFilament(
      [left('PETG', null, 5), left('PETG-CF', null, 4), left('asa', null, 3), left('TPU', null, 2), left('PC', null, 100)],
      MATERIALS,
    );
    expect(stock.map(({ material, asks }) => [material, asks.material])).toEqual([
      ['PETG', ['2']],
      ['PETG-CF', ['4']],
      ['asa', ['3']],
      ['TPU', ['5']],
    ]);
  });

  it('adds up every spool of a material, the heaviest material and colour first', () => {
    const stock = farmFilament(
      [
        left('PLA', '000000FF', 100.7), left('PLA', '101010FF', 50.7), left('PLA', 'FFFFFFFF', 400),
        left('PETG', '000000FF', 900), left('PETG', '000000FF', 0), left('PLA', 'FF0000FF', 0.4),
      ],
      MATERIALS,
    );
    expect(stock.map(({ material, color, grams, asks }) => [material, color, grams, asks.batch_weight_max])).toEqual([
      ['PETG', null, 900, ['900']],
      ['PETG', 'black', 900, ['900']],
      ['PLA', null, 551, ['551']],
      ['PLA', 'white', 400, ['400']],
      ['PLA', 'black', 151, ['151']],
    ]);
  });

  it('with a colour asks for the general ones it answers too', () => {
    expect(colorsOf(left('PLA', '000000FF', 9))).toEqual([['black', 'dark', 'any']]);
    expect(colorsOf(left('PLA', 'FFFFFFFF', 9))).toEqual([['white', 'light', 'any']]);
    // A bright colour is neither dark nor light.
    expect(colorsOf(left('PLA', 'FF0000FF', 9))).toEqual([['red', 'any']]);
    expect(colorsOf(left('PLA', '00AE42FF', 9))).toEqual([['green', 'any']]);
    // Dark blue and bright blue together are not a dark filament.
    expect(colorsOf(left('PLA', '0A2989FF', 9), left('PLA', '0086D6FF', 9))[0]).toEqual(['blue', 'any']);
  });

  it('knows khaki by its shade or its name', () => {
    for (const rgba of ['68724DFF', '6B8E23FF', '4B5320FF']) expect(colorsOf(left('PLA', rgba, 9))[0][0]).toBe('khaky');
    expect(colorsOf(left('PLA', 'C3B091FF', 9, { color_name: 'Khaki' }))[0][0]).toBe('khaky');
    expect(colorsOf(left('PLA', '3F8E43FF', 9))[0][0]).toBe('green');
    expect(colorsOf(left('PLA', '6F5034FF', 9))[0][0]).toBe('brown');
  });

  it('a spool DrukArmy has no one colour for counts in its material only', () => {
    const stock = farmFilament(
      [left('PLA', 'FF69B4FF', 10), left('PLA', '000000FF', 20, { extra_colors: 'FF0000,00FF00' }), left('PLA', null, 30)],
      MATERIALS,
    );
    expect(stock.map(({ color, grams }) => [color, grams])).toEqual([[null, 60]]);
  });

  it('leaves out filament for supports', () => {
    expect(farmFilament([left('PLA', '000000FF', 500, { subtype: 'Support' })], MATERIALS)).toEqual([]);
  });
});

describe('byFarmStock', () => {
  const stock = farmFilament([left('PETG', null, 900), left('PETG-CF', null, 40), left('ASA', null, 300), left('ABS', null, 20)], MATERIALS);

  it('puts first what the farm has most of, and keeps the order of the rest', () => {
    expect(byFarmStock(['PLA', 'TPU 95A', 'PETG Carboon', 'PETG'], stock)).toEqual([
      { name: 'PETG', type: 'PETG', grams: 900 },
      { name: 'PETG Carboon', type: 'PETG-CF', grams: 40 },
      { name: 'PLA', type: 'PLA', grams: 0 },
      { name: 'TPU 95A', type: 'TPU', grams: 0 },
    ]);
  });

  it('reads a name of two materials as the one the farm has more of', () => {
    expect(byFarmStock(['ABS/ASA'], stock)).toEqual([{ name: 'ABS/ASA', type: 'ASA', grams: 300 }]);
    expect(byFarmStock(['ABS/ASA'], [])).toEqual([{ name: 'ABS/ASA', type: 'ABS', grams: 0 }]);
    expect(byFarmStock(['!'], stock)).toEqual([{ name: '!', type: null, grams: 0 }]);
  });
});
