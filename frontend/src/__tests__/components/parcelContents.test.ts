import { describe, expect, it } from 'vitest';
import { parcelContents } from '../../components/drukarmy/parcelContents';

const block = {
  request_id: 123,
  shipping: { method: 'np' as const, cancelled: false, why_not: null, product_id: 7, product_code: ' EXAMPLE-7 ' },
};

describe('PrintArmy parcel contents', () => {
  it('uses the whole current dispatch regardless of the number of boxes', () => {
    expect(parcelContents(123, block, 50, 50)).toBe('Пластик 123 EXAMPLE-7 50шт');
    expect(parcelContents(123, block, 12, 12)).toBe('Пластик 123 EXAMPLE-7 12шт');
  });
  it('uses the verified take on a linked order without a catalog entry', () => {
    const old = { ...block, shipping: { ...block.shipping, product_code: null } };
    const live = { request_id: 123, product_code: 'W12000' };
    expect(parcelContents(123, old, 17, 17, live)).toBe('Пластик 123 W12000 17шт');
    expect(parcelContents(123, old, 17, 18, live)).toBe('');
    expect(parcelContents(123, old, 17, 17, { ...live, request_id: 124 })).toBe('');
    expect(parcelContents(123, block, 17, 17, live)).toBe('');
  });
  it('requires one known product for the exact request', () => {
    expect(parcelContents(123, block, 4, 5)).toBe('');
    expect(parcelContents(123, block, 0, 0)).toBe('');
    expect(parcelContents(999, block, 5, 5)).toBe('');
    expect(parcelContents(null, null, 5, 5)).toBe('');
    for (const product_code of [null, '  ', 'x'.repeat(101), 'a\nb']) {
      expect(parcelContents(123, { ...block, shipping: { ...block.shipping, product_code } }, 1, 1)).toBe('');
    }
  });
});
