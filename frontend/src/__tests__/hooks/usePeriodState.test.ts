/**
 * A page's period is read back from this browser's storage — whatever another
 * version or a hand edit left there must open the page, never break it.
 */

import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { usePeriodState } from '../../hooks/usePeriodState';
import { ALL_TIME } from '../../utils/period';

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe('usePeriodState', () => {
  it('reads back a preset it knows', () => {
    localStorage.setItem('k', JSON.stringify({ preset: 'last-7' }));
    const { result } = renderHook(() => usePeriodState('k'));
    expect(result.current[0]).toEqual({ preset: 'last-7' });
  });

  it('reads back a custom range of real days', () => {
    localStorage.setItem('k', JSON.stringify({ preset: 'custom', dateFrom: '2026-12-01', dateTo: '2026-12-19' }));
    const { result } = renderHook(() => usePeriodState('k'));
    expect(result.current[0]).toEqual({ preset: 'custom', dateFrom: '2026-12-01', dateTo: '2026-12-19' });
  });

  it('reads back a custom range the picker left open', () => {
    localStorage.setItem('k', JSON.stringify({ preset: 'custom', dateTo: '2026-12-19' }));
    const { result } = renderHook(() => usePeriodState('k'));
    expect(result.current[0]).toEqual({ preset: 'custom', dateTo: '2026-12-19' });
  });

  it.each([
    ['an unknown preset', { preset: 'yesterday' }],
    ['a custom range of no days', { preset: 'custom', dateFrom: 5 }],
    ['a custom range with a malformed day', { preset: 'custom', dateFrom: '2026-12-01', dateTo: 'x' }],
    ['no preset', { dateFrom: '2026-12-01' }],
  ])('falls back on %s', (_name, stored) => {
    localStorage.setItem('k', JSON.stringify(stored));
    const { result } = renderHook(() => usePeriodState('k'));
    expect(result.current[0]).toEqual(ALL_TIME);
  });

  it('keeps working when the browser refuses to store', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError');
    });
    const { result } = renderHook(() => usePeriodState('k'));
    act(() => result.current[1]({ preset: 'today' }));
    expect(result.current[0]).toEqual({ preset: 'today' });
  });
});
