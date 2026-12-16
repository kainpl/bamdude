/**
 * What the slicer's `validate` refuses of a combination of settings, and what
 * a slice is sent once that is judged.
 *
 * Both command lines run `validate` on every slice and exit on its first
 * message, so a combination it refuses fails the slice as an out-of-range value
 * does. The checks are read out of the slicer's own `validate`
 * (`scripts/extract_slicer_process_schema.py`, `validate` in the rules file):
 * the spiral vase's needs, a density of 100 % with a pattern the top surface
 * does not take, a line width wider than the nozzle allows.
 *
 * A value the panel or the file's own settings brings into such a combination
 * is held back – shown, said, never sent – so the slice runs with the preset's
 * value instead, as a value outside the range is. What the preset brings alone
 * is said, with the values that would mend it. While the preset's own values
 * are not known, the combination is only said: the values the panel reads in
 * their place are the schema's defaults, which hold nothing back.
 */
import type { SlicerKind } from '../hooks/useSlicerHealth';
import type { DesignOverride } from '../types/plates';
import type { ProcessSchema, SettingValue, ValidateCheck } from '../types/slicerSettings';
import type { DesignRefusal, ValueOrigin } from './slicerSettings';
import { changedValues, designNotTaken, takenValues } from './slicerSettings';

/**
 * A combination the slicer refuses. `keys`: the options in it. `requires`:
 * `when` is on, and `needs` are the values each of the others must take (the
 * one that mends it, where the check names one). `full_density_pattern`: a
 * density of 100 % with `pattern`, which the top surface does not take; `fix`
 * the pattern the slicer's own tab switches to. `line_width`: a width above
 * `max` mm, the printer's `nozzle` mm nozzle (its smallest where `smallest`)
 * times what the slicer allows.
 */
export type Conflict =
  | { kind: 'requires'; keys: string[]; when: string; needs: Array<{ key: string; value: SettingValue | undefined }> }
  | { kind: 'full_density_pattern'; keys: string[]; pattern: string; fix?: string }
  | { kind: 'line_width'; keys: string[]; max: number; nozzle: number; smallest: boolean };

/** The values that mend a combination, where it names them. */
export function conflictFix(conflict: Conflict): Record<string, SettingValue> | null {
  if (conflict.kind === 'requires') {
    if (conflict.needs.some((n) => n.value === undefined)) return null;
    return Object.fromEntries(conflict.needs.map((n) => [n.key, n.value as SettingValue]));
  }
  if (conflict.kind === 'full_density_pattern' && conflict.fix) return { [conflict.keys[1]]: conflict.fix };
  return null;
}

function scalar(value: SettingValue | undefined): string | number | boolean | undefined {
  if (Array.isArray(value)) return value.length === 1 ? value[0] : undefined;
  return value;
}

function asNumber(value: SettingValue | undefined): number | undefined {
  const one = scalar(value);
  if (one === undefined || one === '') return undefined;
  if (typeof one === 'boolean') return one ? 1 : 0;
  const n = Number(String(one).trim().replace(/%$/, ''));
  return Number.isFinite(n) ? n : undefined;
}

function isOn(value: SettingValue | undefined): boolean {
  const one = scalar(value);
  return one === true || one === 1 || ['1', 'true'].includes(String(one).trim().toLowerCase());
}

function holds(op: '!=' | '>' | '>=' | '<' | '<=' | '==', n: number, value: number): boolean {
  switch (op) {
    case '!=':
      return n !== value;
    case '>':
      return n > value;
    case '>=':
      return n >= value;
    case '<':
      return n < value;
    case '<=':
      return n <= value;
    case '==':
      return n === value;
  }
}

/** `validate`'s `EPSILON`: a density is 100 % within it. */
const EPSILON = 1e-4;

/** Every combination of `values` (read over the schema's defaults) the slicer's `validate` refuses. */
export function validateConflicts(
  values: Record<string, SettingValue>,
  schema: ProcessSchema,
  checks: readonly ValidateCheck[],
  nozzles?: readonly number[],
): Conflict[] {
  const read = (key: string): SettingValue | undefined => {
    const value = values[key];
    return value === undefined || value === '' ? schema[key]?.default : value;
  };
  const out: Conflict[] = [];
  for (const check of checks) {
    if (check.kind === 'requires') {
      if (!isOn(read(check.when))) continue;
      const broken = check.refuses.filter((r) => {
        if (r.op === 'true') return isOn(read(r.key));
        const n = asNumber(read(r.key));
        return n !== undefined && r.value !== undefined && holds(r.op, n, r.value);
      });
      if (broken.length === 0) continue;
      out.push({
        kind: 'requires',
        keys: [check.when, ...broken.map((r) => r.key)],
        when: check.when,
        needs: broken.map((r) => ({
          key: r.key,
          // The value that meets the check: the number itself for `!=`, `>`, `<`, off for a switch.
          value:
            r.op === 'true'
              ? false
              : (r.op === '!=' || r.op === '>' || r.op === '<') && r.value !== undefined
                ? schema[r.key]?.type === 'coPercent'
                  ? `${r.value}%`
                  : String(r.value)
                : undefined,
        })),
      });
    } else if (check.kind === 'full_density_pattern') {
      const density = asNumber(read(check.density));
      if (density === undefined || Math.abs(density - check.at) >= EPSILON) continue;
      const pattern = String(scalar(read(check.pattern)) ?? '');
      if ((schema[check.patterns_of]?.enum_values ?? []).includes(pattern)) continue;
      out.push({ kind: 'full_density_pattern', keys: [check.density, check.pattern], pattern, fix: check.fix });
    } else if (nozzles && nozzles.length > 0) {
      const largest = Math.max(...nozzles);
      const smallest = Math.min(...nozzles);
      for (const key of check.keys) {
        const text = String(scalar(read(key)) ?? '').trim();
        const percent = text.endsWith('%');
        const n = Number(text.replace(/%$/, ''));
        // A percent the check does not read as one is no width it holds to the nozzle.
        if (text === '' || !Number.isFinite(n) || (percent && !check.percent_of_largest_nozzle)) continue;
        const width = percent ? (n / 100) * largest : n;
        const toSmallest = check.smallest_nozzle?.includes(key) ?? false;
        const max = toSmallest ? smallest : check.times_largest_nozzle * largest;
        if (width > max + 1e-9) {
          out.push({
            kind: 'line_width',
            keys: [key],
            max: Math.round(max * 1000) / 1000,
            nozzle: toSmallest ? smallest : largest,
            smallest: toSmallest,
          });
        }
      }
    }
  }
  return out;
}

/** What `settleSlice` reads. */
export interface SliceInputs {
  schema: ProcessSchema;
  checks: readonly ValidateCheck[];
  /** The panel's values. */
  values: Record<string, SettingValue>;
  /** The preset's values as the slice runs with them (with the file's support carry). */
  baseline?: Record<string, SettingValue>;
  /** Whether `baseline` is the preset's own; while it is not, a combination is only said. */
  baselineKnown: boolean;
  origin: ValueOrigin;
  /** The file's own settings, the ones ticked, and the slicer that wrote them. */
  design: { offered: readonly DesignOverride[]; selected: ReadonlySet<string> | undefined; slicer: SlicerKind | null };
  /** The printer's nozzle diameters, when known. */
  nozzles?: readonly number[];
}

/** What a slice runs with and is sent, once every value is judged. */
export interface SettledSlice {
  /** The panel's values the slice is sent, before serialisation. */
  sent: Record<string, SettingValue>;
  /** The file's own settings the slice is sent (`design_overrides`). */
  designSent: string[];
  /** Why each ticked file setting this slicer does not take is not sent. */
  designRefusals: Record<string, DesignRefusal>;
  /** The values – the panel's or the file's – a refused combination holds back. */
  held: Set<string>;
  /** The combinations refused, as the values stand before any is held back. */
  conflicts: Conflict[];
  /** Those still refused once the held values are gone: the preset's own. */
  remaining: Conflict[];
  /** What the slice runs with: the preset, the file's values sent, the panel's values sent. */
  effective: Record<string, SettingValue>;
  /**
   * What a value of the panel changes: the baseline with the file's values this
   * slicer takes. A value equal to it is not sent; one equal to the preset but
   * not to a ticked file value is, or the file's would win.
   */
  base: Record<string, SettingValue>;
}

/**
 * Judge every value a slice would carry. The ticked file settings this slicer
 * takes (`designNotTaken`) lie over the baseline, and the panel's values it
 * takes that change that (`changedValues`) over them; a combination it refuses
 * (`validateConflicts`) holds back each value of the panel or the file in it,
 * while the baseline is known.
 */
export function settleSlice(inputs: SliceInputs): SettledSlice {
  const { schema, checks, values, baseline, baselineKnown, origin, design, nozzles } = inputs;
  const designRefusals: Record<string, DesignRefusal> = {};
  const designTaken: Record<string, SettingValue> = {};
  for (const o of design.offered) {
    if (!design.selected?.has(o.key)) continue;
    const refusal = designNotTaken(schema, o.key, o.value as SettingValue, origin.slicer, design.slicer);
    if (refusal) designRefusals[o.key] = refusal;
    else designTaken[o.key] = o.value as SettingValue;
  }
  const base = { ...(baseline ?? {}), ...designTaken };
  const panel = changedValues(values, schema, base, origin);
  // A value equal to the baseline is not sent but is still what the slice runs with.
  const panelTaken = Object.fromEntries(
    Object.entries(takenValues(values, schema, origin)).filter(([, v]) => v !== undefined && v !== ''),
  );
  const effectiveOf = (left: ReadonlySet<string>) => {
    const out: Record<string, SettingValue> = { ...(baseline ?? {}) };
    for (const [key, value] of Object.entries(designTaken)) if (!left.has(key)) out[key] = value;
    for (const [key, value] of Object.entries(panelTaken)) if (!left.has(key)) out[key] = value;
    return out;
  };

  const conflicts = validateConflicts(effectiveOf(new Set()), schema, checks, nozzles);
  const held = new Set<string>();
  if (baselineKnown) {
    for (const conflict of conflicts) {
      for (const key of conflict.keys) if (key in panel || key in designTaken) held.add(key);
    }
  }
  const effective = effectiveOf(held);
  const remaining = held.size > 0 ? validateConflicts(effective, schema, checks, nozzles) : conflicts;
  return {
    sent: Object.fromEntries(Object.entries(panel).filter(([key]) => !held.has(key))),
    designSent: Object.keys(designTaken).filter((key) => !held.has(key)),
    designRefusals,
    held,
    conflicts,
    remaining,
    effective,
    base,
  };
}
