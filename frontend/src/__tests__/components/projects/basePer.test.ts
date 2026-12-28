/**
 * A part's count per unit under the chosen options (spec drukarmy-orders, §3) – the twin of
 * `line_composition.standard_per` and `composition`: the binding decides whether the part is in the
 * kit, the own count of a chosen option how many of it there are.
 */
import { describe, expect, it } from 'vitest';
import { basePer, standardUnder } from '../../../components/projects/useLineKitDraft';

const [o600, o1200, solid, mesh] = [11, 12, 21, 22];
const groups = [
  { id: 1, name: 'Weight', options: [{ id: o600, name: '600' }, { id: o1200, name: '1200' }] },
  { id: 2, name: 'View', options: [{ id: solid, name: 'solid' }, { id: mesh, name: 'mesh' }] },
];
const bushing = { variant_option_ids: [o600, o1200], variant_option_counts: { [o1200]: 8 }, qty_per_unit: 4 };

describe('basePer', () => {
  it('the chosen option decides', () => {
    expect(basePer(bushing, new Set([o1200]), groups)).toBe(8);
    expect(basePer(bushing, new Set([o600]), groups)).toBe(4);
    expect(basePer(bushing, new Set([o1200, mesh]), groups)).toBe(8);
  });

  it('a part the choices leave out has none, whatever its own count', () => {
    const net = { variant_option_ids: [o1200, mesh], variant_option_counts: { [o1200]: 3 }, qty_per_unit: 1 };
    expect(basePer(net, new Set([o1200, solid]), groups)).toBe(0);
    expect(standardUnder(net, new Set([o1200, solid]))).toBe(3);
    expect(basePer(net, new Set([o1200, mesh]), groups)).toBe(3);
  });

  it('an own count never brings a part out of the kit in', () => {
    expect(basePer({ ...bushing, qty_per_unit: 0 }, new Set([o1200]), groups)).toBe(0);
  });

  it('a part without own counts has the general one', () => {
    expect(basePer({ variant_option_ids: [o600], qty_per_unit: 4 }, new Set([o600]), groups)).toBe(4);
  });
});
