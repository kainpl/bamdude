import { describe, expect, it } from 'vitest';
import { splitLast, validPacking } from '../../components/projects/fulfilment/packing';

describe('identical places', () => {
  it('splits the last box while keeping the number issued', () => {
    const boxes = [{ name: 'Large', count: 5, gross_g: 30000, units: 100, tare_g: 400,
      length_mm: 700, width_mm: 400, height_mm: 420, remember: true }];
    expect(validPacking(boxes, 500)).toBe(true);
    expect(validPacking(boxes, 499)).toBe(false);
    const split = splitLast(boxes, 0);
    split[1].gross_g = 29000;
    expect(split[1].remember).toBe(false);
    expect(split.reduce((sum, b) => sum + b.gross_g * b.count, 0)).toBe(149000);
    expect(validPacking(split, 500)).toBe(true);
    expect(validPacking([{ ...split[0], units: null }, split[1]], 500)).toBe(false);
    expect(boxes[0].count).toBe(5);
  });
});
