import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import {
  DENSITY_COMPACT,
  DENSITY_STANDARD,
  DENSITY_STORAGE_KEY,
  applyDensity,
  readDensity,
  saveDensity,
  useInterfaceDensity,
} from '../../utils/interfaceDensity';

const root = document.documentElement;
const prop = (name: string) => root.style.getPropertyValue(name);

afterEach(() => {
  localStorage.removeItem(DENSITY_STORAGE_KEY);
  applyDensity(DENSITY_STANDARD);
});

describe('readDensity', () => {
  it('is the standard look when this browser chose nothing', () => {
    expect(readDensity()).toEqual(DENSITY_STANDARD);
    expect(DENSITY_STANDARD).toEqual({ fontPx: 16, spacingPercent: 100 });
  });

  it('is the standard look when what is stored cannot be read', () => {
    localStorage.setItem(DENSITY_STORAGE_KEY, '{not json');
    expect(readDensity()).toEqual(DENSITY_STANDARD);
    localStorage.setItem(DENSITY_STORAGE_KEY, JSON.stringify({ fontPx: 'big', spacingPercent: null }));
    expect(readDensity()).toEqual(DENSITY_STANDARD);
  });

  it('keeps a stored value inside its range and on its step', () => {
    localStorage.setItem(DENSITY_STORAGE_KEY, JSON.stringify({ fontPx: 30, spacingPercent: 12 }));
    expect(readDensity()).toEqual({ fontPx: 18, spacingPercent: 70 });
    localStorage.setItem(DENSITY_STORAGE_KEY, JSON.stringify({ fontPx: 15.3, spacingPercent: 83 }));
    expect(readDensity()).toEqual({ fontPx: 15.5, spacingPercent: 85 });
  });
});

describe('applyDensity', () => {
  it('scales the spacing step and every text size from the base font', () => {
    expect(DENSITY_COMPACT).toEqual({ fontPx: 15, spacingPercent: 80 });
    applyDensity(DENSITY_COMPACT);
    expect(prop('--spacing')).toBe('0.2rem');
    expect(prop('--text-base')).toBe('0.9375rem');
    expect(prop('--text-sm')).toBe('0.8203rem');
    expect(prop('--text-xs')).toBe('0.7031rem');
    expect(prop('--text-2xl')).toBe('1.4063rem');
  });

  it('leaves the stylesheet alone for the standard look', () => {
    applyDensity(DENSITY_COMPACT);
    applyDensity(DENSITY_STANDARD);
    expect(prop('--spacing')).toBe('');
    expect(prop('--text-sm')).toBe('');
  });
});

describe('saveDensity', () => {
  it('stores a choice, applies it and forgets it again for the standard look', () => {
    saveDensity(DENSITY_COMPACT);
    expect(JSON.parse(localStorage.getItem(DENSITY_STORAGE_KEY)!)).toEqual(DENSITY_COMPACT);
    expect(prop('--spacing')).toBe('0.2rem');
    saveDensity(DENSITY_STANDARD);
    expect(localStorage.getItem(DENSITY_STORAGE_KEY)).toBeNull();
    expect(prop('--spacing')).toBe('');
  });

  it('keeps what it saves inside the range', () => {
    expect(saveDensity({ fontPx: 9, spacingPercent: 500 })).toEqual({ fontPx: 12, spacingPercent: 110 });
  });
});

describe('useInterfaceDensity', () => {
  it('follows a choice saved elsewhere on the page', () => {
    const { result } = renderHook(() => useInterfaceDensity());
    expect(result.current).toEqual(DENSITY_STANDARD);
    act(() => { saveDensity(DENSITY_COMPACT); });
    expect(result.current).toEqual(DENSITY_COMPACT);
  });
});
