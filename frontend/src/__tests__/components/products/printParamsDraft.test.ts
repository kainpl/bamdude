/** The section «Print parameters» of a part's window, as plain data (spec drukarmy-files §1). */
import { describe, expect, it } from 'vitest';
import type { PartPrintParams } from '../../../api/client';
import { draftOf, paramsBody, sameAlready, wrongField } from '../../../components/products/printParamsDraft';

const NOTHING: PartPrintParams = {
  layer_height: null, wall_loops: null, top_layers: null, bottom_layers: null, infill_percent: null, infill_type: null,
  supports: null, materials: null, nozzles: null, color: null, print_minutes: null, weight_g: null, supports_g: null,
  notes: null, unread: {}, source: null,
};
const said = (over: Partial<PartPrintParams>): PartPrintParams => ({ ...NOTHING, ...over });
const EMPTY = {
  layer_height: null, wall_loops: null, top_layers: null, bottom_layers: null, infill_percent: null, infill_type: null,
  supports: null, materials: null, nozzles: null, color: null, notes: null, keep_unread: [],
};

describe('what is sent', () => {
  it('sends nothing when the section was not touched', () => {
    for (const stored of [null, said({ layer_height: 0.2, nozzles: ['0.4'], weight_g: 35 }), said({ unread: { wall_loops: '2-3' } })]) {
      expect(paramsBody(draftOf(stored), stored)).toBeUndefined();
    }
  });

  it('keeps «not said», without and with supports apart', () => {
    const draft = draftOf(null);
    expect(paramsBody({ ...draft, supports: false }, null)).toEqual({ ...EMPTY, supports: false });
    expect(paramsBody({ ...draft, supports: true }, null)).toEqual({ ...EMPTY, supports: true });
    expect(paramsBody({ ...draft, supports: null }, said({ supports: false }))).toEqual(EMPTY);
  });

  it('sends the whole section, a field of blanks as «not said»', () => {
    const stored = said({ layer_height: 0.2, materials: ['PETG'], notes: 'повільно' });
    expect(paramsBody({ ...draftOf(stored), wall_loops: '4', notes: '  ' }, stored)).toEqual({
      ...EMPTY, layer_height: 0.2, wall_loops: 4, materials: ['PETG'],
    });
  });

  it('takes 0,2 as 0.2', () => {
    expect(paramsBody({ ...draftOf(null), layer_height: ' 0,2 ', nozzles: ['0,4'] }, null)).toEqual({
      ...EMPTY, layer_height: 0.2, nozzles: [0.4],
    });
    expect(paramsBody({ ...draftOf(null), layer_height: '0,2' }, said({ layer_height: 0.2 }))).toBeUndefined();
  });

  it('keeps the unread words nobody touched, and lets go what was crossed out or typed over', () => {
    const stored = said({ unread: { wall_loops: '2-3', top_layers: '4+' } });
    const draft = draftOf(stored);
    expect(paramsBody({ ...draft, wall_loops: '3' }, stored)).toEqual({ ...EMPTY, wall_loops: 3, keep_unread: ['top_layers'] });
    expect(paramsBody({ ...draft, unread: { top_layers: '4+' } }, stored)).toEqual({ ...EMPTY, keep_unread: ['top_layers'] });
  });

  it('shows an infill known only by its number', () => {
    const stored = said({ source: { from: 'drukarmy', updated_at: null, infill_number: 7 } });
    expect(draftOf(stored).unread).toEqual({ infill_type: '№7' });
    expect(paramsBody({ ...draftOf(stored), unread: {} }, stored)).toEqual(EMPTY);
  });
});

describe('what cannot be', () => {
  it.each([
    ['layer_height', '0'], ['layer_height', '2.1'], ['layer_height', 'тонкий'], ['wall_loops', '1.5'], ['wall_loops', '-1'],
    ['top_layers', '100'], ['infill_percent', '150'],
  ] as const)('%s «%s»', (field, text) => {
    expect(wrongField({ ...draftOf(null), [field]: text })).toBe(field);
  });

  it('a nozzle that is no diameter', () => {
    expect(wrongField({ ...draftOf(null), nozzles: ['0.4', 'велике'] })).toBe('nozzles');
    expect(wrongField({ ...draftOf(null), nozzles: ['0.4', '0,6'], infill_percent: '12,5', wall_loops: '0' })).toBeNull();
  });
});

describe('the same already', () => {
  const draft = draftOf(said({ layer_height: 0.2, materials: ['PETG', 'PLA'], color: 'Чорний', nozzles: ['0.4'] }));

  it('compares what divides parts, whatever the case and the order', () => {
    const other = said({ layer_height: 0.2, materials: ['pla', 'petg'], color: 'чорний', nozzles: ['0.4'], notes: 'своя', weight_g: 9 });
    expect(sameAlready(draft, other)).toBe(true);
    expect(sameAlready(draft, { ...other, wall_loops: 3 })).toBe(false);
    expect(sameAlready(draft, null)).toBe(false);
  });

  it('an unread word is a difference', () => {
    expect(sameAlready(draftOf(null), said({ unread: { wall_loops: '2-3' } }))).toBe(false);
    expect(sameAlready(draftOf(null), said({ notes: 'x' }))).toBe(true);
  });
});
