/**
 * `stock_changed` through the real `request()` path (final review M4): each changed row keeps
 * whether it is a position's «from reserve» row, so the dialog can tell it from the free row.
 */

import { describe, it, expect, vi, afterEach, type MockInstance } from 'vitest';
import { api, ApiError } from '../../api/client';

describe('stock_changed refusal', () => {
  let fetchSpy: MockInstance<typeof globalThis.fetch>;
  afterEach(() => fetchSpy.mockRestore());

  it('carries each changed row with its from_reserve', async () => {
    fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            detail: {
              error: 'stock_changed',
              message: 'Stock changed since it was read',
              rows: [
                { kind: 'item', id: 5, from_reserve: true, expected: 3, current: 1 },
                { kind: 'part', id: 11, from_reserve: false, expected: 4, current: 2 },
                { kind: 'nope', id: 1, expected: 1, current: 1 },
              ],
            },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        ),
      ),
    );
    let refusal: ApiError | null = null;
    try {
      await api.createWriteOff({ note: 'x', lines: [{ item_id: 5, qty: 1, expected: 3 }] });
    } catch (e) {
      refusal = e as ApiError;
    }
    expect(refusal?.code).toBe('stock_changed');
    expect(refusal?.stockRows).toEqual([
      { kind: 'item', id: 5, from_reserve: true, expected: 3, current: 1 },
      { kind: 'part', id: 11, from_reserve: false, expected: 4, current: 2 },
    ]);
  });
});
