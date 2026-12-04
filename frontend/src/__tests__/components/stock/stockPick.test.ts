/**
 * The selection after a `stock_changed` refusal (final review I1, M4): a row the operator
 * lowered keeps its quantity; only a row still at everything there follows the shelf; a
 * position's free row and its «from reserve» row are told apart.
 */

import { describe, it, expect } from 'vitest';
import { applyChangedRows, pickKey } from '../../../components/stock/stockPick';
import type { PickedRow } from '../../../components/stock/stockPick';

const row = (over: Partial<PickedRow>): PickedRow => ({
  kind: 'item',
  id: 5,
  label: 'SK-0005',
  productName: 'Lamp',
  qty: 10,
  expected: 10,
  fromReserve: false,
  ...over,
});

const pick = (...rows: PickedRow[]) => new Map(rows.map((r) => [pickKey(r.kind, r.id, r.fromReserve), r]));

describe('applyChangedRows', () => {
  it('a write-off row the operator lowered keeps its quantity when the shelf grew', () => {
    const { selection } = applyChangedRows(
      pick(row({ qty: 2 })),
      [{ kind: 'item', id: 5, from_reserve: false, expected: 10, current: 11 }],
      'write_off',
    );
    expect(selection.get('item:5:false')).toMatchObject({ qty: 2, expected: 11 });
  });

  it('a write-off row still at everything there follows the shelf', () => {
    const { selection } = applyChangedRows(
      pick(row({})),
      [{ kind: 'item', id: 5, from_reserve: false, expected: 10, current: 11 }],
      'write_off',
    );
    expect(selection.get('item:5:false')).toMatchObject({ qty: 11, expected: 11 });
  });

  it('a lowered row above what is left now is cut to it', () => {
    const { selection } = applyChangedRows(
      pick(row({ qty: 8 })),
      [{ kind: 'item', id: 5, from_reserve: false, expected: 10, current: 3 }],
      'write_off',
    );
    expect(selection.get('item:5:false')).toMatchObject({ qty: 3, expected: 3 });
  });

  it('a change of the «from reserve» row leaves the free row of the same position alone', () => {
    const { selection, changed } = applyChangedRows(
      pick(row({ qty: 3, expected: 3 }), row({ qty: 3, expected: 3, fromReserve: true })),
      [{ kind: 'item', id: 5, from_reserve: true, expected: 3, current: 1 }],
      'issue',
    );
    expect(selection.get('item:5:false')).toMatchObject({ qty: 3, expected: 3 });
    expect(selection.get('item:5:true')).toMatchObject({ qty: 1, expected: 1 });
    expect([...changed.keys()]).toEqual(['item:5:true']);
  });
});
