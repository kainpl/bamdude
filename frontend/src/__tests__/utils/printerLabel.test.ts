import { describe, expect, it } from 'vitest';
import type { Printer } from '../../api/client';
import { comparePrinterByLabel, comparePrinterLike, comparePrinterNames } from '../../utils/printerLabel';

describe('printer name order', () => {
  it.each([
    ['Printer 2', 'Printer 10'],
    ['Ірпінь-1', 'Їжак-1'],
    ['Гірка', 'Ґанок'],
    ['Цех-10', 'A1Mini-2'],
  ])('puts %s before %s', (first, second) => {
    expect(comparePrinterNames(first, second)).toBeLessThan(0);
  });

  it('ignores case', () => {
    expect(comparePrinterNames('Цех-2', 'цех-2')).toBe(0);
  });

  it('sorts active names and archived display labels numerically, keeping archived printers last', () => {
    const printers = [
      { id: 10, name: 'A', archived: true },
      { id: 1, name: 'Workshop 10' },
      { id: 2, name: 'Z', archived: true },
      { id: 3, name: 'Workshop 2' },
    ] as Printer[];
    const t = (key: string) => key;
    const byId = new Map(printers.map(p => [String(p.id), p]));
    const ids = printers.map(p => p.id);
    expect(printers.sort((a, b) => comparePrinterLike(a, b, t)).map(p => p.id)).toEqual([3, 1, 2, 10]);
    expect(ids.sort((a, b) => comparePrinterByLabel(a, b, byId, t))).toEqual([3, 1, 2, 10]);
  });
});
