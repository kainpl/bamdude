import type { StockChangedRow } from '../../api/client';

/** A row the dialog will send: what it is, how many, and what the picker showed of it. */
export interface PickedRow {
  kind: 'item' | 'part';
  id: number;
  /** `SK-0012 · configuration` for a position; the part's name for a part. */
  label: string;
  productName: string;
  /** '' — not typed yet; such a row is not sent by an issue. */
  qty: number | '';
  /** Free units the picker showed — or, `fromReserve`, the reserve held without an order. */
  expected: number;
  fromReserve: boolean;
}

export const pickKey = (kind: 'item' | 'part', id: number, fromReserve: boolean) => `${kind}:${id}:${fromReserve}`;

/** Is the row's quantity one the server takes: a whole number from 1 to what is there. */
export const qtyValid = (row: PickedRow) =>
  row.qty !== '' && Number.isInteger(row.qty) && row.qty >= 1 && row.qty <= row.expected;

/** The selection after a `stock_changed` refusal: each changed row now expects what is there.
 *  A write-off row still at everything there follows the shelf; a quantity the operator
 *  typed — and an issue's — is kept, cut to what is there now (final review I1). A row with
 *  nothing left leaves the selection. A position's free row and its «from reserve» row are
 *  told apart (M4). */
export function applyChangedRows(
  selection: Map<string, PickedRow>,
  rows: StockChangedRow[],
  mode: 'write_off' | 'issue',
): { selection: Map<string, PickedRow>; changed: Map<string, StockChangedRow> } {
  const next = new Map(selection);
  const changed = new Map<string, StockChangedRow>();
  for (const row of rows) {
    for (const [key, picked] of selection) {
      if (
        picked.kind !== row.kind ||
        picked.id !== row.id ||
        picked.fromReserve !== row.from_reserve ||
        picked.expected !== row.expected
      )
        continue;
      changed.set(key, row);
      if (row.current <= 0) {
        next.delete(key);
        continue;
      }
      const untouched = mode === 'write_off' && picked.qty === picked.expected;
      const qty = untouched ? row.current : picked.qty === '' ? '' : Math.min(picked.qty, row.current);
      next.set(key, { ...picked, expected: row.current, qty });
    }
  }
  return { selection: next, changed };
}
