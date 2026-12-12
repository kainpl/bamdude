// @vitest-environment node
/**
 * A group's filament rule, added in the editor the way the server stores it
 * (`core/filament_scope.clean_rules`): what the card shows before saving is
 * what the group will hold after.
 */
import { describe, expect, it } from 'vitest';
import type { FilamentRule } from '../../api/client';
import { withFilamentRule } from '../../utils/filamentRules';

describe('withFilamentRule', () => {
  const pla: FilamentRule = { match: 'material', value: 'PLA' };

  it('trims, and upper-cases a material', () => {
    expect(withFilamentRule([], 'material', '  petg-cf ')).toEqual([{ match: 'material', value: 'PETG-CF' }]);
  });

  it('keeps a slicer filament id as written – ids are case-sensitive names', () => {
    expect(withFilamentRule([], 'filament_id', ' GFL99 ')).toEqual([{ match: 'filament_id', value: 'GFL99' }]);
    expect(withFilamentRule([], 'filament_id', 'Pa240002')).toEqual([{ match: 'filament_id', value: 'Pa240002' }]);
  });

  it('adds no repeat, case ignored, and hands back the same list', () => {
    const rules = [pla, { match: 'filament_id' as const, value: 'GFL99' }];
    expect(withFilamentRule(rules, 'material', 'pla')).toBe(rules);
    expect(withFilamentRule(rules, 'filament_id', 'gfl99')).toBe(rules);
  });

  it('a material and an id with the same text are two rules', () => {
    expect(withFilamentRule([pla], 'filament_id', 'PLA')).toEqual([pla, { match: 'filament_id', value: 'PLA' }]);
  });

  it('adds nothing for blank input', () => {
    const rules = [pla];
    expect(withFilamentRule(rules, 'material', '   ')).toBe(rules);
  });
});
