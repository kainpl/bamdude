import { afterEach, describe, expect, it } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { aBoolean, oneOf, usePersistedPrefs, type PrefsSchema } from '../../hooks/usePersistedPrefs';

interface Prefs extends Record<string, unknown> {
  view: 'a' | 'b';
  open: boolean;
}
const KEY = 'test-prefs';
const DEFAULTS: Prefs = { view: 'a', open: false };
const SCHEMA: PrefsSchema<Prefs> = { view: oneOf(['a', 'b'] as const), open: aBoolean };

const stored = () => JSON.parse(localStorage.getItem(KEY)!);
const mount = () => renderHook(() => usePersistedPrefs(KEY, DEFAULTS, SCHEMA));

describe('usePersistedPrefs', () => {
  afterEach(() => localStorage.removeItem(KEY));

  it('starts from the defaults when nothing is stored', () => {
    expect(mount().result.current[0]).toEqual(DEFAULTS);
  });

  it('reads each field on its own: a bad one falls back alone', () => {
    localStorage.setItem(KEY, JSON.stringify({ view: 'b', open: 'yes' }));
    expect(mount().result.current[0]).toEqual({ view: 'b', open: false });
  });

  it('survives a stored value that is not an object', () => {
    for (const raw of ['not json', '[1,2]', '"b"', 'null']) {
      localStorage.setItem(KEY, raw);
      expect(mount().result.current[0]).toEqual(DEFAULTS);
    }
  });

  it('writes the whole object, and two patches in one tick both land', () => {
    const { result } = mount();
    act(() => {
      result.current[1]({ view: 'b' });
      result.current[1]({ open: true });
    });
    expect(result.current[0]).toEqual({ view: 'b', open: true });
    expect(stored()).toEqual({ view: 'b', open: true });
  });

  it('keeps a field it does not know (a newer build wrote it)', () => {
    localStorage.setItem(KEY, JSON.stringify({ view: 'a', density: 'compact' }));
    const { result } = mount();
    act(() => result.current[1]({ open: true }));
    expect(stored()).toEqual({ view: 'a', open: true, density: 'compact' });
  });
});
