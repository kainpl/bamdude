/**
 * A line's configuration caption names every chosen option — the standard ones too
 * (owner 2026-12-05, spec order-line-edit-one-dialog): an operator who picked a kind,
 * a type and a weight reads all three, not only the one that differs. Whether the kit
 * differs from the standard is said by the accent (`isNonStandardConfiguration`), not
 * by leaving options out.
 */
import { describe, it, expect } from 'vitest';
import i18n from '../../../i18n';
import type { DispatchNoteLine, LineConfiguration } from '../../../api/client';
import { isNonStandardConfiguration, lineConfigLabel } from '../../../components/projects/lineConfigLabel';
import { configurationText } from '../../../components/stock/documentText';

const t = i18n.t.bind(i18n);

const threeGroups: LineConfiguration = {
  choices: [
    { group_id: 1, group_name: 'Вид', option_id: 11, option_name: 'класичний', is_default: true },
    { group_id: 2, group_name: 'Тип', option_id: 21, option_name: 'з ручкою', is_default: true },
    { group_id: 3, group_name: 'Вага', option_id: 31, option_name: '500', is_default: false },
  ],
  changed_parts: [],
};

describe('lineConfigLabel', () => {
  it('names every chosen option, the standard ones too', () => {
    expect(lineConfigLabel(threeGroups, 'product', t)).toBe('Вид: класичний · Тип: з ручкою · Вага: 500');
  });

  it('names every option of an all-standard kit, and the kit stays standard', () => {
    const standard = { ...threeGroups, choices: threeGroups.choices.map((c) => ({ ...c, is_default: true })) };
    expect(lineConfigLabel(standard, 'product', t)).toBe('Вид: класичний · Тип: з ручкою · Вага: 500');
    expect(isNonStandardConfiguration(standard)).toBe(false);
  });

  it('counts the changed parts after the options', () => {
    expect(
      lineConfigLabel(
        {
          choices: [{ group_id: 3, group_name: 'Хвіст', option_id: 12, option_name: 'кутовий', is_default: true }],
          changed_parts: [{ part_id: 5, name: 'Колба', qty: 2, standard_qty: 1 }],
        },
        'product',
        t,
      ),
    ).toBe('Хвіст: кутовий · 1 part changed');
  });

  it('says nothing for a product without variants and changes', () => {
    expect(lineConfigLabel({ choices: [], changed_parts: [] }, 'product', t)).toBe('');
  });

  it('says parts only for a parts line', () => {
    expect(lineConfigLabel({ choices: [], changed_parts: [] }, 'parts', t)).toBe('parts only');
  });
});

describe('configurationText (documents)', () => {
  const row = (configuration: LineConfiguration): DispatchNoteLine => ({
    position: 1,
    product_id: 1,
    product_name: 'Ваза',
    sku: 'W43713',
    configuration,
    part_name: null,
    quantity: 1,
  });

  it('names every chosen option and each changed part by name', () => {
    const text = configurationText(
      row({ ...threeGroups, changed_parts: [{ part_id: 5, name: 'Колба', qty: 2, standard_qty: 1 }] }),
      t,
    );
    expect(text).toBe('Вид: класичний · Тип: з ручкою · Вага: 500 · Колба × 2');
  });

  it('says nothing for a product without variants and changes', () => {
    expect(configurationText(row({ choices: [], changed_parts: [] }), t)).toBe('');
  });
});
