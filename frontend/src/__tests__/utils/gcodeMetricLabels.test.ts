import { describe, it, expect } from 'vitest';
import en from '../../i18n/locales/en';
import uk from '../../i18n/locales/uk';
import { METRICS } from '../../lib/gcodeToolpath';

describe('G-code analysis mode labels', () => {
  it('names both existing and new selectable modes in each UI language', () => {
    for (const locale of [en, uk]) for (const key of ['filament', 'feature', 'height', 'width', 'detail', ...METRICS]) {
      const value = (locale.gcodeMetrics as Record<string, unknown>)[key];
      expect(value, key).toBeTypeOf('string');
      expect(value, key).not.toBe('');
    }
  });
});
