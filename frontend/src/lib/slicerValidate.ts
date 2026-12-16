/**
 * What the slicer's `validate` refuses of a combination of settings, and what
 * a slice is sent once that is judged.
 *
 * Both command lines run `validate` on every slice and exit on its first
 * message, so a combination it refuses fails the slice as an out-of-range value
 * does. The checks are read out of the slicer's own `validate` and
 * `Print::validate` (`scripts/extract_slicer_process_schema.py`, `validate` in
 * the rules file): the spiral vase's needs, a density of 100 % with a pattern
 * the top surface does not take, a line width wider than the nozzle allows or
 * no wider than the layer, a layer higher than the nozzle, OrcaSlicer's bridge
 * narrower than the layer and its organic tree's tip and branch.
 *
 * A nozzle the print uses depends on the model's filaments; where the
 * printer's nozzles differ, a check is judged against the one that refuses
 * least (a layer and a width against the largest, a support line against the
 * smallest), so what is held back is refused whichever the print uses. What
 * needs the model – several objects in spiral vase mode, the prime tower – is
 * the slicer's to judge.
 *
 * A value the panel or the file's own settings brings into such a combination
 * is held back – shown, said, never sent – so the slice runs with the preset's
 * value instead, as a value outside the range is. What the preset brings alone
 * is said, with the values that would mend it. While the preset's own values
 * are not known, the values the panel reads in their place are the schema's
 * defaults: a combination that rests on one of them is only said, and one the
 * panel's and the file's values make alone – the spiral vase and three walls
 * both set here, a width against the printer's read nozzles – is held back as
 * before, since no preset value can mend it.
 */
import type { SlicerKind } from '../hooks/useSlicerHealth';
import type { DesignOverride } from '../types/plates';
import type { ProcessSchema, SettingValue, ValidateCheck, ValueCondition, ValueTest } from '../types/slicerSettings';
import type { DesignRefusal, ValueOrigin } from './slicerSettings';
import { changedValues, designNotTaken, takenValues } from './slicerSettings';

/**
 * A combination the slicer refuses. `keys`: the options in it. `requires`:
 * `when` is on, and `needs` are the values each of the others must take (the
 * one that mends it, where the check names one). `full_density_pattern`: a
 * density of 100 % with `pattern`, which the top surface does not take; `fix`
 * the pattern the slicer's own tab switches to. `line_width`: a width above
 * `max` mm, the printer's `nozzle` mm nozzle (its smallest where `smallest`)
 * times what the slicer allows. `layer_nozzle`: a layer higher than the
 * `nozzle` mm nozzle. `line_width_layer`: `widths` no wider than the layer,
 * `layer` mm. `bridge_layer`: the bridge narrower than the layer while the
 * `thick` switches are not all on. `organic_tree`: the tip or the branch
 * below `min` mm (`times` the support line for the branch), or the branch
 * below the tip; the support line is its own width or, where that is 0, the
 * fallback, and then both are named. Each one's `keys`: the values compared
 * first, then the switches its condition holds by.
 */
export type Conflict =
  | { kind: 'requires'; keys: string[]; when: string; needs: Array<{ key: string; value: SettingValue | undefined }> }
  | { kind: 'full_density_pattern'; keys: string[]; pattern: string; fix?: string }
  | { kind: 'line_width'; keys: string[]; max: number; nozzle: number; smallest: boolean }
  | { kind: 'layer_nozzle'; keys: string[]; nozzle: number }
  | { kind: 'line_width_layer'; keys: string[]; widths: string[]; layer: number }
  | { kind: 'bridge_layer'; keys: string[]; layer: number; thick: string[] }
  | { kind: 'organic_tree'; keys: string[]; check: 'tip' | 'branch' | 'branch_tip'; min: number; times?: number };

/** Every option a check names: the values it compares, and those its condition tests. */
export function checkKeys(check: ValidateCheck): string[] {
  const tested = (when?: ValueCondition) => (when ?? []).flat().map((t) => t.key);
  switch (check.kind) {
    case 'requires':
      return [check.when, ...check.refuses.map((r) => r.key)];
    case 'full_density_pattern':
      return [check.density, check.pattern, check.patterns_of];
    case 'line_width':
    case 'layer_nozzle':
      return check.keys;
    case 'object_line_width':
      return [check.layer, ...check.keys, ...Object.values(check.when ?? {}).flatMap(tested)];
    case 'bridge_layer':
      return [check.key, check.layer, ...tested(check.when)];
    case 'organic_tree':
      return [check.tip, check.branch, ...check.width, ...tested(check.when)];
  }
}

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

/** `libslic3r`'s `EPSILON`: a density is 100 % within it, an organic tree's width is compared less it. */
const EPSILON = 1e-4;

/** Whether one option's test holds. */
function testHolds(test: ValueTest, read: (key: string) => SettingValue | undefined): boolean {
  const value = read(test.key);
  switch (test.op) {
    case 'true':
      return isOn(value);
    case 'false':
      return !isOn(value);
    case '>': {
      const n = asNumber(value);
      return n !== undefined && test.value !== undefined && n > test.value;
    }
    case 'in':
      return (test.values ?? []).includes(String(scalar(value) ?? ''));
  }
}

/** The options whose tests make `when` hold (none for no condition), or null where it does not hold. */
function heldBy(when: ValueCondition | undefined, read: (key: string) => SettingValue | undefined): string[] | null {
  const keys: string[] = [];
  for (const group of when ?? []) {
    const met = group.filter((test) => testHolds(test, read));
    if (met.length === 0) return null;
    keys.push(...met.map((test) => test.key));
  }
  return keys;
}

/** A width as written: its number and whether it is a percent; null where it is no width. */
function widthText(value: SettingValue | undefined): { n: number; percent: boolean } | null {
  const text = String(scalar(value) ?? '').trim();
  const n = Number(text.replace(/%$/, ''));
  return text === '' || !Number.isFinite(n) ? null : { n, percent: text.endsWith('%') };
}

const round = (n: number) => Math.round(n * 1000) / 1000;
const unique = (keys: string[]) => [...new Set(keys)];

/**
 * Every combination of `values` (read over the schema's defaults) the slicer's
 * `validate` and `Print::validate` refuse. `nozzles`: the printer's nozzle
 * diameters; `primaryNozzle`: its process preset nozzle (Bambu Studio's
 * `printer_variant`, else the first of them).
 */
export function validateConflicts(
  values: Record<string, SettingValue>,
  schema: ProcessSchema,
  checks: readonly ValidateCheck[],
  nozzles?: readonly number[],
  primaryNozzle?: number,
): Conflict[] {
  const read = (key: string): SettingValue | undefined => {
    const value = values[key];
    return value === undefined || value === '' ? schema[key]?.default : value;
  };
  const known = nozzles !== undefined && nozzles.length > 0;
  const largest = known ? Math.max(...nozzles) : undefined;
  const smallest = known ? Math.min(...nozzles) : undefined;
  const primary = primaryNozzle ?? (known ? nozzles[0] : undefined);
  const out: Conflict[] = [];
  // A width over its bound: the tightest of `validate`'s and each object's, said once.
  const tooWide = new Map<string, Extract<Conflict, { kind: 'line_width' }>>();
  const wide = (key: string, max: number, nozzle: number, toSmallest: boolean) => {
    const was = tooWide.get(key);
    if (!was || max < was.max) {
      tooWide.set(key, { kind: 'line_width', keys: [key], max: round(max), nozzle, smallest: toSmallest });
    }
  };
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
    } else if (check.kind === 'line_width') {
      if (largest === undefined || smallest === undefined) continue;
      for (const key of check.keys) {
        const width = widthText(read(key));
        // A percent the check does not read as one is no width it holds to the nozzle.
        if (!width || (width.percent && !check.percent_of_largest_nozzle)) continue;
        const value = width.percent ? (width.n / 100) * largest : width.n;
        const toSmallest = check.smallest_nozzle?.includes(key) ?? false;
        const max = toSmallest ? smallest : check.times_largest_nozzle * largest;
        if (value > max + 1e-9) wide(key, max, toSmallest ? smallest : largest, toSmallest);
      }
    } else if (check.kind === 'layer_nozzle') {
      // A nozzle the print uses is at most the largest: a layer above it is refused whichever.
      const nozzle = check.nozzle === 'primary' ? primary : largest;
      if (nozzle === undefined) continue;
      for (const key of check.keys) {
        const height = asNumber(read(key));
        if (height !== undefined && height > nozzle) out.push({ kind: 'layer_nozzle', keys: [key], nozzle });
      }
    } else if (check.kind === 'object_line_width') {
      const layer = asNumber(read(check.layer));
      const narrow: string[] = [];
      const switches: string[] = [];
      for (const key of check.keys) {
        const met = heldBy(check.when?.[key], read);
        const width = widthText(read(key));
        // 0 is the slicer's automatic width, which it always takes.
        if (met === null || !width || width.n === 0) continue;
        if (width.percent && (!check.percent_of_used_nozzle || largest === undefined)) continue;
        // A percent is of a nozzle the print uses: at most the largest, so no wider than it makes it.
        const value = width.percent ? (largest! * width.n) / 100 : width.n;
        if (layer !== undefined && value <= layer) {
          narrow.push(key);
          switches.push(...met);
        }
        const nozzle = check.nozzle === 'primary' ? primary : largest;
        if (nozzle !== undefined && value > check.times_nozzle * nozzle + 1e-9) {
          wide(key, check.times_nozzle * nozzle, nozzle, false);
        }
      }
      if (narrow.length > 0 && layer !== undefined) {
        out.push({
          kind: 'line_width_layer',
          keys: unique([check.layer, ...narrow, ...switches]),
          widths: narrow,
          layer,
        });
      }
    } else if (check.kind === 'bridge_layer') {
      const met = heldBy(check.when, read);
      const layer = asNumber(read(check.layer));
      const width = widthText(read(check.key));
      if (met === null || layer === undefined || !width) continue;
      if (width.percent && largest === undefined) continue;
      // A percent of the nozzle of the bridge's own filament: at most the largest.
      const value = width.percent ? (largest! * width.n) / 100 : width.n;
      if (value > 0 && value < layer) {
        out.push({
          kind: 'bridge_layer',
          keys: unique([check.key, check.layer, ...met]),
          layer,
          thick: check.when.flat().map((t) => t.key),
        });
      }
    } else if (check.kind === 'organic_tree') {
      const met = heldBy(check.when, read);
      if (met === null) continue;
      const [own, fallback] = check.width;
      const widthKey = (asNumber(read(own)) ?? 0) > 0 ? own : fallback;
      // The support line's own 0 chooses the fallback: it is part of the combination.
      const lineKeys = widthKey === fallback ? [widthKey, own] : [widthKey];
      const width = widthText(read(widthKey));
      // The support line: an amount, a percent of the support filament's nozzle or, at 0, the nozzle itself;
      // a nozzle the print uses is at least the smallest, so the line is at least what this makes it.
      const line = !width
        ? undefined
        : width.percent
          ? smallest !== undefined
            ? (smallest * width.n) / 100
            : undefined
          : width.n > 0
            ? width.n
            : smallest;
      const tip = asNumber(read(check.tip));
      const branch = asNumber(read(check.branch));
      if (line !== undefined) {
        const least = Math.fround(line);
        if (tip !== undefined && tip < least - EPSILON) {
          out.push({ kind: 'organic_tree', check: 'tip', keys: unique([check.tip, ...lineKeys, ...met]), min: round(least) });
        }
        if (branch !== undefined && branch < check.branch_times * least - EPSILON) {
          out.push({
            kind: 'organic_tree',
            check: 'branch',
            keys: unique([check.branch, ...lineKeys, ...met]),
            min: round(check.branch_times * least),
            times: check.branch_times,
          });
        }
      }
      if (branch !== undefined && tip !== undefined && branch < tip) {
        out.push({ kind: 'organic_tree', check: 'branch_tip', keys: unique([check.branch, check.tip, ...met]), min: tip });
      }
    }
  }
  return [...out, ...tooWide.values()];
}

/**
 * Whether a combination stands whatever the preset holds: its switch and one
 * value it refuses, both set by `ours`; every other one's values and switches
 * all set by `ours` (a nozzle is the printer's, read).
 */
export function certainWithout(conflict: Conflict, ours: (key: string) => boolean): boolean {
  if (conflict.kind === 'requires') return ours(conflict.when) && conflict.needs.some((n) => ours(n.key));
  return conflict.keys.every(ours);
}

/** What `settleSlice` reads. */
export interface SliceInputs {
  schema: ProcessSchema;
  checks: readonly ValidateCheck[];
  /** The panel's values. */
  values: Record<string, SettingValue>;
  /** The preset's values as the slice runs with them (with the file's support carry). */
  baseline?: Record<string, SettingValue>;
  /**
   * Whether `baseline` is the preset's own. While it is not, a combination is
   * held back only where the panel's and the file's values make it alone.
   */
  baselineKnown: boolean;
  origin: ValueOrigin;
  /** The file's own settings, the ones ticked, and the slicer that wrote them. */
  design: { offered: readonly DesignOverride[]; selected: ReadonlySet<string> | undefined; slicer: SlicerKind | null };
  /** The printer's nozzle diameters, when known. */
  nozzles?: readonly number[];
  /** The printer preset's own nozzle (`printer_variant`), when it names one. */
  primaryNozzle?: number;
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
 * (`validateConflicts`) holds back each value of the panel or the file in it –
 * while the baseline is not known, only a combination those values make alone
 * (`certainWithout`).
 */
export function settleSlice(inputs: SliceInputs): SettledSlice {
  const { schema, checks, values, baseline, baselineKnown, origin, design, nozzles, primaryNozzle } = inputs;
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

  const conflicts = validateConflicts(effectiveOf(new Set()), schema, checks, nozzles, primaryNozzle);
  const ours = (key: string) => key in panel || key in designTaken;
  const held = new Set<string>();
  for (const conflict of conflicts) {
    if (!baselineKnown && !certainWithout(conflict, ours)) continue;
    for (const key of conflict.keys) if (ours(key)) held.add(key);
  }
  const effective = effectiveOf(held);
  const remaining =
    held.size > 0 ? validateConflicts(effective, schema, checks, nozzles, primaryNozzle) : conflicts;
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
