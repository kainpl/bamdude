/** How a part is printed, one line under its name (spec drukarmy-orders, «Параметри друку»). */
import { afterEach, describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import i18n from '../../../../i18n';
import type { PartPrintParams as Params } from '../../../../api/client';
import { PartPrintParams } from '../../../../components/products/detail/PartPrintParams';
import { render } from '../../../utils';

const NOTHING: Params = {
  layer_height: null,
  wall_loops: null,
  top_layers: null,
  bottom_layers: null,
  infill_percent: null,
  infill_type: null,
  supports: null,
  materials: null,
  nozzles: null,
  color: null,
  print_minutes: null,
  weight_g: null,
  supports_g: null,
  notes: null,
  unread: {},
  source: null,
};
const line = (params: Partial<Params> | null) => {
  render(<PartPrintParams params={params && { ...NOTHING, ...params }} />);
  return screen.queryByTestId('part-print-params');
};
/** The units keep their number beside them with a hard space. */
const hint = (shown: HTMLElement | null) => shown?.dataset.hint?.replace(/\u00a0/g, ' ');

describe('PartPrintParams', () => {
  afterEach(() => i18n.changeLanguage('en'));

  it('shows what a slicer is set to, and the rest in a hint', async () => {
    await i18n.changeLanguage('uk');
    const shown = line({
      layer_height: 0.2,
      wall_loops: 3,
      top_layers: 5,
      infill_percent: 15,
      infill_type: 'gyroid',
      supports: false,
      materials: ['PETG', 'ABS'],
      nozzles: ['0.4'],
      color: 'black',
      print_minutes: 95,
      weight_g: 42.5,
      supports_g: 0,
      notes: 'Без кайми',
    });
    expect(shown).toHaveTextContent(/^0\.2 мм · 3 стінки · 15 % · PETG, ABS$/);
    expect(hint(shown)?.split('\n')).toEqual([
      'Верхні шари: 5',
      'Тип заповнення: gyroid',
      'Підтримки: Ні',
      'Сопло: 0.4',
      'Колір: Чорний',
      'Час друку: 1 год 35 хв',
      'Вага: 43 г',
      'Без кайми',
    ]);
  });

  it('shows a value nobody could read as it came', () => {
    const shown = line({ layer_height: 0.2, unread: { wall_loops: '3-4', infill_percent: '15-20%', weight_g: 'about 40' } });
    expect(shown).toHaveTextContent(/^0\.2 mm · Walls: 3-4 · Infill: 15-20%$/);
    expect(hint(shown)).toBe('Weight: about 40');
  });

  it('shows the rest itself when there is nothing else', () => {
    const shown = line({ weight_g: 40, notes: 'No brim' });
    expect(shown).toHaveTextContent(/^Weight: 40\s?g · No brim$/);
    expect(hint(shown)).toBeUndefined();
  });

  it.each([null, {}, { source: { from: 'drukarmy', updated_at: null } }])('is not there for a part without any: %j', (params) => {
    expect(line(params)).toBeNull();
  });
});
