import type { FilamentRule } from '../api/client';

/** ``rules`` with one more, stored as the server stores it (``clean_rules``): trimmed, a
 *  material upper-cased, no repeat (case ignored). The same list back when nothing is added. */
export function withFilamentRule(rules: FilamentRule[], match: FilamentRule['match'], raw: string): FilamentRule[] {
  const trimmed = raw.trim();
  if (!trimmed) return rules;
  const value = match === 'material' ? trimmed.toUpperCase() : trimmed;
  if (rules.some((r) => r.match === match && r.value.toUpperCase() === value.toUpperCase())) return rules;
  return [...rules, { match, value }];
}
